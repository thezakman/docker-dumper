# docker-dumper

Pull a Docker image and extract its filesystem layers into a local directory — flattened into a single browsable rootfs. Handy for forensics, malware/artifact triage, image inspection, or grabbing files out of an image without running a container.

## Features

- Pulls any image by name/tag (`nginx`, `ubuntu:22.04`, `user/repo:tag`).
- Flattens all layers into one directory tree (whiteouts handled).
- Works **with Docker** (`docker pull` + `docker save`) or **without it** — a
  registry-only mode talks straight to the Docker Hub registry API.
- Platform selection (`--platform linux/arm64`, etc.).
- Cleans up after itself (removes the pulled image and intermediate tar unless
  told to keep them).

## Install

```bash
pip install .
```

Or run without installing:

```bash
python -m docker_dumper nginx
```

## Usage

```bash
docker-dumper nginx
docker-dumper ubuntu:22.04 --platform linux/arm64
docker-dumper myregistry/app:v2 -o ./app-rootfs -f
docker-dumper --registry dasa/proxy      # skip Docker, pull via registry API
```

### Options

| Flag | Description |
|------|-------------|
| `image` | Docker image, e.g. `nginx`, `user/repo:tag` |
| `-p`, `--platform` | Target platform (default `linux/amd64`) |
| `-o`, `--output` | Output directory (default: image name in cwd) |
| `-f`, `--force` | Overwrite output directory without asking |
| `-y`, `--yes` | Auto-confirm all prompts (implies `--force`) |
| `--keep-image` | Don't remove the Docker image after extraction |
| `--keep-tar` | Keep the intermediate tar file |
| `--registry` | Skip Docker, pull directly from the Docker Hub registry API |
| `-q`, `--quiet` | Suppress command echo output |
| `-V`, `--version` | Show version |

## Requirements

- Python 3.8+
- Docker (optional — falls back to `--registry` mode if unavailable)

## License

MIT — see [LICENSE](LICENSE).
