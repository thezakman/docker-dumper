#!/usr/bin/env python3
import subprocess
import sys
import os
import shutil
import json
import tarfile
import urllib.request
import urllib.error

def run(cmd, check=True, capture=False):
    print(f"\033[36m▶ {cmd}\033[0m")
    result = subprocess.run(cmd, shell=True, check=check,
                            capture_output=capture, text=True)
    return result

def fetch_tags(name):
    if "/" not in name:
        name = f"library/{name}"
    url = f"https://registry.hub.docker.com/v2/repositories/{name}/tags/?page_size=50&ordering=last_updated"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "docker-dumper"})
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read())
            return [t["name"] for t in data.get("results", [])]
    except Exception:
        return []

def main():
    if len(sys.argv) < 2:
        print(f"Usage: {sys.argv[0]} <image> [--platform linux/amd64]")
        print(f"Example: {sys.argv[0]} user/docker")
        sys.exit(1)

    image = sys.argv[1]
    platform = "linux/amd64"

    for i, arg in enumerate(sys.argv[2:], 2):
        if arg == "--platform" and i + 1 < len(sys.argv):
            platform = sys.argv[i + 1]

    if ":" in image:
        name, tag = image.rsplit(":", 1)
    else:
        name, tag = image, "latest"
        image = f"{image}:latest"

    dir_name = name.replace("/", "_")
    tar_file = f"{dir_name}.tar"
    base_dir = os.getcwd()
    work_dir = os.path.join(base_dir, dir_name)

    if os.path.exists(work_dir):
        print(f"\033[33m⚠ Directory {work_dir} already exists. Remove it? [y/N]\033[0m", end=" ")
        if input().strip().lower() != "y":
            print("Aborted.")
            sys.exit(1)
        shutil.rmtree(work_dir)

    # Check Docker daemon
    daemon_check = run('docker info', check=False, capture=True)
    if daemon_check.returncode != 0:
        print("\033[33m⚠ Docker daemon is not running.\033[0m")
        choice = input("\033[36mWant me to start it? [Y/n]: \033[0m").strip().lower()
        if choice in ("", "y", "yes"):
            print("\033[36m▶ Starting Docker...\033[0m")
            run('open -a Docker', check=False)
            import time
            for _ in range(30):
                time.sleep(2)
                if run('docker info', check=False, capture=True).returncode == 0:
                    print("\033[1;32m✓ Docker is ready.\033[0m")
                    break
            else:
                print("\033[31m✗ Docker did not start in time. Try starting it manually.\033[0m")
                sys.exit(1)
        else:
            print("Aborted.")
            sys.exit(1)

    # Pull
    print(f"\n\033[1;32m[1/6] Pulling {image} ({platform})\033[0m")
    pull = run(f'docker pull --platform {platform} {image}', check=False)
    if pull.returncode != 0:
        print(f"\033[33m\n⚠ Pull failed for '{image}'. Fetching available tags...\033[0m")
        tags = fetch_tags(name)
        if tags:
            print(f"\033[1mAvailable tags for {name}:\033[0m")
            for i, t in enumerate(tags, 1):
                print(f"  {i:3d}) {t}")
            choice = input(f"\n\033[36mPick a tag number (or type it manually): \033[0m").strip()
            if choice.isdigit() and 1 <= int(choice) <= len(tags):
                tag = tags[int(choice) - 1]
            else:
                tag = choice
            image = f"{name}:{tag}"
            print(f"\n\033[1;32m[1/6] Retrying pull: {image}\033[0m")
            retry = run(f'docker pull --platform {platform} {image}', check=False)
            if retry.returncode != 0:
                print(f"\033[31m✗ Failed to pull '{image}'.\033[0m")
                sys.exit(1)
        else:
            print(f"\033[31m✗ Could not fetch tags for {name}. Check the image name.\033[0m")
            sys.exit(1)

    # Save
    print(f"\n\033[1;32m[2/6] Saving image to {tar_file}\033[0m")
    run(f'docker save -o {tar_file} {image}')

    # Extract image tar
    print(f"\n\033[1;32m[3/6] Extracting image archive\033[0m")
    os.makedirs(work_dir, exist_ok=True)
    run(f'tar -xf {tar_file} -C {work_dir}')

    # Extract rootfs from layers
    print(f"\n\033[1;32m[4/6] Extracting rootfs from layers\033[0m")
    rootfs_dir = os.path.join(work_dir, "rootfs")
    os.makedirs(rootfs_dir, exist_ok=True)

    blobs_dir = os.path.join(work_dir, "blobs", "sha256")
    layers_extracted = 0

    if os.path.isdir(blobs_dir):
        # OCI layout
        for f in sorted(os.listdir(blobs_dir)):
            path = os.path.join(blobs_dir, f)
            if not os.path.isfile(path):
                continue
            try:
                with tarfile.open(path) as tf:
                    tf.extractall(rootfs_dir)
                    layers_extracted += 1
                    print(f"  ✓ layer {f[:16]}...")
            except (tarfile.TarError, Exception):
                pass
    else:
        # Docker v1/v2 layout — layers inside per-layer dirs
        manifest_path = os.path.join(work_dir, "manifest.json")
        if os.path.exists(manifest_path):
            with open(manifest_path) as mf:
                manifest = json.load(mf)
            layer_files = manifest[0].get("Layers", [])
            for layer_rel in layer_files:
                layer_path = os.path.join(work_dir, layer_rel)
                if os.path.isfile(layer_path):
                    try:
                        with tarfile.open(layer_path) as tf:
                            tf.extractall(rootfs_dir)
                            layers_extracted += 1
                            print(f"  ✓ {layer_rel}")
                    except (tarfile.TarError, Exception) as e:
                        print(f"  ✗ {layer_rel}: {e}")

    print(f"  → {layers_extracted} layers extracted")

    # Clean intermediate files, keep only rootfs
    print(f"\n\033[1;32m[5/7] Cleaning intermediate files\033[0m")
    for entry in os.listdir(work_dir):
        if entry == "rootfs":
            continue
        path = os.path.join(work_dir, entry)
        if os.path.isdir(path):
            shutil.rmtree(path)
        else:
            os.remove(path)
        print(f"  ✓ Removed {entry}")

    # Move rootfs contents up to work_dir
    rootfs_dir_tmp = rootfs_dir + "_tmp"
    os.rename(rootfs_dir, rootfs_dir_tmp)
    for entry in os.listdir(rootfs_dir_tmp):
        src = os.path.join(rootfs_dir_tmp, entry)
        dst = os.path.join(work_dir, entry)
        os.rename(src, dst)
    os.rmdir(rootfs_dir_tmp)
    print(f"  ✓ Moved rootfs contents to {work_dir}")

    # Docker history
    print(f"\n\033[1;32m[6/7] Docker history\033[0m")
    run(f'docker history {image}')

    # Cleanup
    print(f"\n\033[1;32m[7/7] Cleanup\033[0m")
    run(f'docker rmi {image}')
    os.remove(tar_file)
    print(f"  ✓ Removed {tar_file}")

    # Summary
    dir_size = subprocess.run(f'du -sh {work_dir}', shell=True,
                               capture_output=True, text=True).stdout.strip()
    print(f"\n\033[1;32m✔ Done!\033[0m")
    print(f"  Image:  {image}")
    print(f"  Rootfs: {work_dir} ({dir_size.split()[0]})")
    print(f"  Layers: {layers_extracted}")

if __name__ == "__main__":
    main()
