#!/usr/bin/env python3
"""Pull a Docker image and extract its filesystem layers into a local directory."""

import argparse
import io
import json
import os
import shlex
import shutil
import subprocess
import sys
import tarfile
import time
import urllib.error
import urllib.request

from docker_dumper import __version__

CYAN = "\033[36m"
GREEN = "\033[1;32m"
YELLOW = "\033[33m"
RED = "\033[31m"
BOLD = "\033[1m"
DIM = "\033[2m"
RESET = "\033[0m"

V1_FORMAT_ERROR = "Docker Image Format v1"


def _c(color, text):
    if not sys.stdout.isatty():
        return text
    return f"{color}{text}{RESET}"


def _step(n, total, msg):
    print(_c(GREEN, f"\n[{n}/{total}] {msg}"))


def _run(cmd, check=True, capture=False, quiet=False):
    if not quiet and not capture:
        print(_c(CYAN, f"▶ {shlex.join(cmd)}"))
    return subprocess.run(cmd, check=check, capture_output=capture, text=True)


def _safe_extract(tf, dest):
    try:
        tf.extractall(dest, filter="data")
    except TypeError:
        tf.extractall(dest)


# ---------------------------------------------------------------------------
# Docker Hub helpers
# ---------------------------------------------------------------------------

def fetch_tags(name):
    if "/" not in name:
        name = f"library/{name}"
    url = f"https://registry.hub.docker.com/v2/repositories/{name}/tags/?page_size=50&ordering=last_updated"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": f"docker-dumper/{__version__}"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            return [t["name"] for t in data.get("results", [])]
    except Exception:
        return []


def _registry_token(repo):
    url = f"https://auth.docker.io/token?service=registry.docker.io&scope=repository:{repo}:pull"
    req = urllib.request.Request(url, headers={"User-Agent": f"docker-dumper/{__version__}"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return json.loads(resp.read())["token"]


def _registry_manifest(repo, tag, token):
    url = f"https://registry-1.docker.io/v2/{repo}/manifests/{tag}"
    headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": f"docker-dumper/{__version__}",
    }
    accept_types = [
        "application/vnd.docker.distribution.manifest.v2+json",
        "application/vnd.oci.image.manifest.v1+json",
        "application/vnd.docker.distribution.manifest.v1+prettyjws",
    ]
    for accept in accept_types:
        try:
            req = urllib.request.Request(url, headers={**headers, "Accept": accept})
            with urllib.request.urlopen(req, timeout=15) as resp:
                return json.loads(resp.read())
        except urllib.error.HTTPError:
            continue
    return None


def registry_pull(name, tag, work_dir):
    """Download layers directly from Docker Hub registry API (v1/v2 fallback)."""
    repo = name if "/" in name else f"library/{name}"
    print(_c(CYAN, f"▶ Pulling via registry API ({repo}:{tag})"))

    try:
        token = _registry_token(repo)
    except Exception as e:
        print(_c(RED, f"✗ Registry auth failed: {e}"))
        sys.exit(1)

    manifest = _registry_manifest(repo, tag, token)
    if not manifest:
        print(_c(RED, "✗ Could not fetch manifest from registry."))
        sys.exit(1)

    if "fsLayers" in manifest:
        raw = [layer["blobSum"] for layer in reversed(manifest["fsLayers"])]
    elif "layers" in manifest:
        raw = [layer["digest"] for layer in manifest["layers"]]
    else:
        print(_c(RED, "✗ Unknown manifest format."))
        sys.exit(1)

    seen = set()
    digests = []
    for d in raw:
        if d not in seen:
            seen.add(d)
            digests.append(d)

    os.makedirs(work_dir, exist_ok=True)
    auth_headers = {
        "Authorization": f"Bearer {token}",
        "User-Agent": f"docker-dumper/{__version__}",
    }
    count = 0
    total = len(digests)

    for i, digest in enumerate(digests, 1):
        blob_url = f"https://registry-1.docker.io/v2/{repo}/blobs/{digest}"
        short = digest.split(":")[-1][:12]
        print(f"  ↓ [{i}/{total}] {short}...", end="", flush=True)
        try:
            req = urllib.request.Request(blob_url, headers=auth_headers)
            with urllib.request.urlopen(req, timeout=300) as resp:
                blob = resp.read()
            with tarfile.open(fileobj=io.BytesIO(blob)) as tf:
                _safe_extract(tf, work_dir)
                count += 1
                mb = len(blob) / 1_048_576
                print(f" ✓ ({mb:.1f} MB)")
        except tarfile.TarError:
            print(f" {_c(DIM, 'skip (config)')}")
        except Exception as e:
            print(f" {_c(RED, f'✗ {e}')}")

    return count


# ---------------------------------------------------------------------------
# Docker daemon
# ---------------------------------------------------------------------------

def ensure_docker(auto_yes):
    """Return True if Docker is available, False otherwise."""
    if _run(["docker", "info"], check=False, capture=True).returncode == 0:
        return True

    print(_c(YELLOW, "⚠ Docker daemon is not running."))

    if auto_yes:
        start = True
    else:
        choice = input(_c(CYAN, "Start Docker? [Y/n/r] (r = skip, use registry): ")).strip().lower()
        if choice == "r":
            return False
        start = choice in ("", "y", "yes")

    if not start:
        sys.exit(1)

    print(_c(CYAN, "▶ Starting Docker..."))
    if sys.platform == "darwin":
        subprocess.run(["open", "-a", "Docker"], check=False)
    elif sys.platform == "linux":
        subprocess.run(["sudo", "systemctl", "start", "docker"], check=False)
    else:
        print(_c(RED, "✗ Don't know how to start Docker on this platform."))
        sys.exit(1)

    for _ in range(30):
        time.sleep(2)
        if _run(["docker", "info"], check=False, capture=True).returncode == 0:
            print(_c(GREEN, "✓ Docker is ready."))
            return True

    print(_c(RED, "✗ Docker did not start in time."))
    sys.exit(1)


# ---------------------------------------------------------------------------
# Docker pull with v1 fallback
# ---------------------------------------------------------------------------

def pull_image(image, name, tag, platform, auto_yes):
    """Try docker pull; on v1 format error return 'v1'. On success return the image string."""
    result = subprocess.run(
        ["docker", "pull", "--platform", platform, image],
        capture_output=True, text=True,
    )
    output = (result.stdout or "") + (result.stderr or "")
    if output.strip():
        print(output.strip())

    if result.returncode == 0:
        return image

    if V1_FORMAT_ERROR in output:
        print(_c(YELLOW, "\n⚠ Image uses deprecated Docker v1 format."))
        print(_c(CYAN, "  Falling back to direct registry download..."))
        return None

    print(_c(YELLOW, f"\n⚠ Pull failed for '{image}'. Fetching available tags..."))
    tags = fetch_tags(name)
    if not tags:
        print(_c(RED, f"✗ Could not fetch tags for '{name}'. Check the image name."))
        sys.exit(1)

    print(_c(BOLD, f"\nAvailable tags for {name}:"))
    for i, t in enumerate(tags, 1):
        marker = " ←" if t == "latest" else ""
        print(f"  {i:3d}) {t}{_c(DIM, marker)}")

    choice = input(_c(CYAN, "\nPick a number or type a tag: ")).strip()
    if choice.isdigit() and 1 <= int(choice) <= len(tags):
        tag = tags[int(choice) - 1]
    else:
        tag = choice

    image = f"{name}:{tag}"
    print(_c(GREEN, f"\nRetrying: {image}"))
    retry = subprocess.run(
        ["docker", "pull", "--platform", platform, image],
        capture_output=True, text=True,
    )
    retry_output = (retry.stdout or "") + (retry.stderr or "")
    if retry_output.strip():
        print(retry_output.strip())

    if retry.returncode != 0:
        if V1_FORMAT_ERROR in retry_output:
            print(_c(YELLOW, "\n⚠ Image uses deprecated Docker v1 format."))
            print(_c(CYAN, "  Falling back to direct registry download..."))
            return None
        print(_c(RED, f"✗ Failed to pull '{image}'."))
        sys.exit(1)

    return image


# ---------------------------------------------------------------------------
# Layer extraction (from docker save output)
# ---------------------------------------------------------------------------

def extract_layers(work_dir):
    rootfs_dir = os.path.join(work_dir, "rootfs")
    os.makedirs(rootfs_dir, exist_ok=True)
    count = 0

    blobs_dir = os.path.join(work_dir, "blobs", "sha256")

    if os.path.isdir(blobs_dir):
        for f in sorted(os.listdir(blobs_dir)):
            path = os.path.join(blobs_dir, f)
            if not os.path.isfile(path):
                continue
            try:
                with tarfile.open(path) as tf:
                    _safe_extract(tf, rootfs_dir)
                    count += 1
                    print(f"  ✓ layer {f[:16]}...")
            except (tarfile.TarError, OSError):
                pass
    else:
        manifest_path = os.path.join(work_dir, "manifest.json")
        if os.path.exists(manifest_path):
            with open(manifest_path) as mf:
                manifest = json.load(mf)
            for layer_rel in manifest[0].get("Layers", []):
                layer_path = os.path.join(work_dir, layer_rel)
                if os.path.isfile(layer_path):
                    try:
                        with tarfile.open(layer_path) as tf:
                            _safe_extract(tf, rootfs_dir)
                            count += 1
                            print(f"  ✓ {layer_rel}")
                    except (tarfile.TarError, OSError) as e:
                        print(f"  ✗ {layer_rel}: {e}")

    return rootfs_dir, count


def flatten_rootfs(work_dir, rootfs_dir):
    for entry in os.listdir(work_dir):
        if entry == "rootfs":
            continue
        path = os.path.join(work_dir, entry)
        if os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)

    tmp = rootfs_dir + "_tmp"
    os.rename(rootfs_dir, tmp)
    for entry in os.listdir(tmp):
        src = os.path.join(tmp, entry)
        dst = os.path.join(work_dir, entry)
        if os.path.exists(dst):
            if os.path.isdir(dst):
                shutil.rmtree(dst)
            else:
                os.remove(dst)
        os.rename(src, dst)
    os.rmdir(tmp)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(
        prog="docker-dumper",
        description="Pull a Docker image and extract its filesystem into a local directory.",
        epilog="Examples:\n"
               "  docker-dumper nginx\n"
               "  docker-dumper ubuntu:22.04 --platform linux/arm64\n"
               "  docker-dumper myregistry/app:v2 -o ./app-rootfs -f\n"
               "  docker-dumper --registry dasa/proxy\n",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("image", help="Docker image (e.g. nginx, user/repo:tag)")
    parser.add_argument("--platform", "-p", default="linux/amd64",
                        help="target platform (default: linux/amd64)")
    parser.add_argument("-o", "--output",
                        help="output directory (default: image name in cwd)")
    parser.add_argument("-f", "--force", action="store_true",
                        help="overwrite output directory without asking")
    parser.add_argument("-y", "--yes", action="store_true",
                        help="auto-confirm all prompts (implies --force)")
    parser.add_argument("--keep-image", action="store_true",
                        help="don't remove the Docker image after extraction")
    parser.add_argument("--keep-tar", action="store_true",
                        help="keep the intermediate tar file")
    parser.add_argument("--registry", action="store_true",
                        help="skip Docker, pull directly from Docker Hub registry API")
    parser.add_argument("-q", "--quiet", action="store_true",
                        help="suppress command echo output")
    parser.add_argument("-V", "--version", action="version",
                        version=f"%(prog)s {__version__}")
    args = parser.parse_args()

    if args.yes:
        args.force = True

    if ":" in args.image:
        name, tag = args.image.rsplit(":", 1)
    else:
        name, tag = args.image, "latest"

    image = f"{name}:{tag}"
    dir_name = args.output or name.replace("/", "_")
    work_dir = os.path.abspath(dir_name)
    tar_file = work_dir + ".tar"

    if os.path.exists(work_dir):
        if args.force:
            shutil.rmtree(work_dir)
        else:
            print(_c(YELLOW, f"⚠ {work_dir} already exists. Remove? [y/N]"), end=" ")
            if input().strip().lower() != "y":
                sys.exit(1)
            shutil.rmtree(work_dir)

    use_registry = args.registry

    if not use_registry:
        has_docker = ensure_docker(args.yes)
        if not has_docker:
            use_registry = True

    # ── Registry-only path ────────────────────────────────────────────
    if use_registry:
        _step(1, 2, f"Pulling {image} (registry API)")
        layers = registry_pull(name, tag, work_dir)
        print(f"  → {layers} layer{'s' if layers != 1 else ''} extracted")

        result = subprocess.run(["du", "-sh", work_dir], capture_output=True, text=True)
        size = result.stdout.strip().split()[0] if result.returncode == 0 else "?"

        _step(2, 2, "Done!")
        print(f"  Image:    {image}")
        print(f"  Method:   registry API (no Docker)")
        print(f"  Rootfs:   {work_dir} ({size})")
        print(f"  Layers:   {layers}")
        return

    # ── Docker path (with v1 fallback) ────────────────────────────────
    steps = 5

    _step(1, steps, f"Pulling {image} ({args.platform})")
    pulled = pull_image(image, name, tag, args.platform, args.yes)

    if pulled is None:
        # v1 fallback — switch to registry path
        _step(2, 3, f"Downloading layers from registry")
        layers = registry_pull(name, tag, work_dir)
        print(f"  → {layers} layer{'s' if layers != 1 else ''} extracted")

        result = subprocess.run(["du", "-sh", work_dir], capture_output=True, text=True)
        size = result.stdout.strip().split()[0] if result.returncode == 0 else "?"

        _step(3, 3, "Done!")
        print(f"  Image:    {image}")
        print(f"  Method:   registry API (v1 format fallback)")
        print(f"  Rootfs:   {work_dir} ({size})")
        print(f"  Layers:   {layers}")
        return

    image = pulled

    # 2 — Save
    _step(2, steps, "Saving image to tar")
    _run(["docker", "save", "-o", tar_file, image], quiet=args.quiet)
    tar_size = os.path.getsize(tar_file)
    print(f"  ✓ {tar_size / 1_048_576:.1f} MB")

    # 3 — Extract image archive
    _step(3, steps, "Extracting image archive")
    os.makedirs(work_dir, exist_ok=True)
    with tarfile.open(tar_file) as tf:
        _safe_extract(tf, work_dir)

    # 4 — Extract rootfs
    _step(4, steps, "Extracting rootfs from layers")
    rootfs_dir, layers = extract_layers(work_dir)
    print(f"  → {layers} layer{'s' if layers != 1 else ''} extracted")
    flatten_rootfs(work_dir, rootfs_dir)

    # 5 — Cleanup
    _step(5, steps, "Cleanup")
    if not args.keep_image:
        _run(["docker", "rmi", image], check=False, quiet=args.quiet)
        print(f"  ✓ Removed image {image}")
    else:
        print(_c(GREEN, "\nDocker history:"))
        _run(["docker", "history", image], check=False, quiet=args.quiet)

    if args.keep_tar:
        print(f"  → Kept {tar_file}")
    else:
        os.remove(tar_file)
        print(f"  ✓ Removed tar")

    # Summary
    result = subprocess.run(["du", "-sh", work_dir], capture_output=True, text=True)
    size = result.stdout.strip().split()[0] if result.returncode == 0 else "?"

    print(_c(GREEN, "\n✔ Done!"))
    print(f"  Image:    {image}")
    print(f"  Platform: {args.platform}")
    print(f"  Rootfs:   {work_dir} ({size})")
    print(f"  Layers:   {layers}")


if __name__ == "__main__":
    main()
