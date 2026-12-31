# Agent Instructions

This repository builds DPDK container images. Each image is described by one YAML spec in `builds/`. CI builds and smoke-tests the spec in a pull request, and publishes the image to Docker Hub after a merge to `main`. The spec format is documented in `README.md`.

This file and `.cursor/rules/dpdk-images.mdc` have the same content. Change both together.

## Hard rules

- Never set `cpu_instruction_set` to `native`, or get the same effect through `extra_meson_options`.
- Never push to `main`, and never merge a pull request. Merging publishes the image, so a human decides.
- Never edit the secrets, login or publish steps in `.github/workflows/build.yml`, or the conditions on them.
- Never make a failure pass by weakening `scripts/validate.py`, `scripts/smoke-test.sh`, a checksum or the compatibility matrix.
- Never silently drop or replace something the user asked for.

## Handling a build request

### 1. Write the spec

Work on a new branch from an up-to-date `main`:

```sh
git fetch origin
git switch -c build/<spec-name> origin/main
```

Create `builds/<spec-name>.yaml`, named `dpdk-` followed by the image tag. Map the request like this:

| Field | How to fill it in |
| --- | --- |
| `base_os` | "Rocky 9" is `rockylinux:9`, "Ubuntu 24.04" is `ubuntu:24.04`, "Debian 12" is `debian:12` |
| `dpdk_version` | Exactly as requested, quoted. `"25.11"` is not `"25.11.4"` |
| `compiler` | `gcc` or `clang`; add a version such as `gcc-14` only if requested |
| `cpu_instruction_set` | Zen 3, 4 and 5 are `znver3`, `znver4` and `znver5`; "portable" or "any x86" is `generic` |
| `image_name` | `dpdk`, unless the user names another. Do not ask |
| `enable_drivers` | Only if the user names drivers; see below |
| `extra_tools` | Only the tools the user names |
| `tag` | Omit it, unless the spec sets drivers, Meson options, ipsec-mb or tools. The derived tag leaves those out, so then set the derived tag plus a suffix, e.g. `25.11-rockylinux9-clang22-znver5-ice-perf` |

Ask the user only if `base_os`, `dpdk_version`, `compiler` or `cpu_instruction_set` is missing or ambiguous, and ask for everything missing in one question. Leave out optional fields that were not requested.

**Drivers.** Setting `enable_drivers` builds only the listed drivers, and DPDK does not add the drivers they depend on:

- Always include `net/null`. The smoke test needs it.
- `ice` is `net/ice` plus `net/iavf`. For DPDK 24.x, also add `common/iavf`.
- `mlx5` is `net/mlx5`, `common/mlx5` and `bus/auxiliary`, but **it cannot be built yet**. It needs rdma-core: the development package in the builder stage, and the runtime packages in the final stage, because rdma-core loads its mlx5 provider as a plugin that `ldd` does not show. The template installs neither. Tell the user, and ask whether to build without mlx5 or to add rdma-core support first. Do not spend CI attempts on it.
- For other drivers, look in `drivers/<class>/<name>/meson.build` in the DPDK source. `deps` lists the drivers it needs, and `dependency()` or `find_library()` the system libraries.

Example, for "DPDK 25.11 on Rocky 9 with clang, znver5, the ice driver, plus perf":

```yaml
base_os: rockylinux:9
dpdk_version: "25.11"
compiler: clang
cpu_instruction_set: znver5
enable_drivers: [net/null, net/ice, net/iavf]
extra_tools: [perf]
image_name: dpdk
tag: 25.11-rockylinux9-clang22-znver5-ice-perf
```

### 2. Validate

```sh
pip install pyyaml jinja2
python scripts/validate.py builds/*.yaml
python scripts/render.py builds/<spec-name>.yaml
```

Validating every spec together also catches duplicate image tags. Fix mistakes in the spec yourself. If the requested combination is not supported, do not swap in another version: report the validator's message and the closest supported options, and let the user choose. Add a version to `compat-matrix.yaml` only if the user asks, using official sources, and never guess a value.

### 3. Open a pull request and watch CI

Commit only the spec:

```sh
git add builds/<spec-name>.yaml
git commit -m "Add <spec-name> build spec"
git push -u origin HEAD
gh pr create --base main --title "Add <spec-name> build spec" --body "<the request, and the image tag>"
gh run list --branch "$(git branch --show-current)" --event pull_request --limit 1
gh run watch <run-id> --exit-status
```

The run can take a few seconds to appear. Check that it belongs to the commit you just pushed.

### 4. If CI fails

```sh
gh run view <run-id> --log-failed
```

Find the root cause, fix it in the spec, template, scripts or matrix, commit, push to the same branch, and watch the new run. Retry **at most 3 times**, counting re-runs. Then stop and report what fails, the relevant log lines, what you tried, and what you suggest.

- `this machine's CPU cannot run an image built for ...`: the GitHub runner lacks the instruction set. The image itself may be fine. `gh run rerun <run-id> --failed` may get a different machine, but this is unlikely to help for `znver5`. Do not change `cpu_instruction_set` to get a pass; report it.
- `Cannot build explicitly requested driver`: the log gives the reason. Add a missing driver to `enable_drivers`. A missing system library needs a change to the template and matrix, in both stages if it is loaded at run time.
- Checksum mismatch: stop and report it. Do not update the checksum just to get past it.

### 5. Report

When CI passes, get the image size from the summary table in the log:

```sh
gh run view <run-id> --log | grep "| Image size |" -A 2
```

Report the pull request link, the image tag, and the image size. Say that merging publishes the image as `<DOCKERHUB_USERNAME>/<image_name>:<tag>`, and leave the merge to the user.

## Running an image on a DPDK host

Give users this information when they ask how to run an image. The host must have hugepages reserved, the IOMMU enabled, and the NIC bound to `vfio-pci`. Do this on the host: the image has no `dpdk-devbind.py`.

```sh
docker run --rm -it \
  --network host \
  -v /dev/hugepages:/dev/hugepages \
  --device /dev/vfio/vfio \
  --device /dev/vfio/<iommu-group> \
  --cap-add IPC_LOCK \
  --cap-add SYS_NICE \
  --ulimit memlock=-1 \
  <DOCKERHUB_USERNAME>/dpdk:<tag> \
  dpdk-testpmd -l 0-3 -a <pci-address> -- -i
```

| Flag | Why |
| --- | --- |
| `-v /dev/hugepages:/dev/hugepages` | DPDK allocates its memory from the host's hugepages |
| `--device /dev/vfio/vfio`, `--device /dev/vfio/<iommu-group>` | Access to the NIC. Find the group with `readlink /sys/bus/pci/devices/<pci-address>/iommu_group` |
| `--cap-add IPC_LOCK`, `--ulimit memlock=-1` | Pin memory for DMA |
| `--cap-add SYS_NICE` | Docker's default seccomp profile blocks NUMA memory placement without it |
| `--network host` | Only needed to reach host network interfaces, e.g. for `net/af_packet`; NICs bound to `vfio-pci` do not need it |

- Prefer these flags to `--privileged`, which gives the container full access to the host. Use `--privileged` only to rule out a permission problem, or when there is no IOMMU. VFIO's no-IOMMU mode and `igb_uio` need physical addresses, and so `SYS_ADMIN` and more.
- The host CPU must support the image's `cpu_instruction_set`.
- `net/ice` needs its DDP firmware package from the host: add `-v /lib/firmware:/lib/firmware:ro`. The `ice.pkg` file must be uncompressed, because the image is built without libarchive.

### perf

- **Match the host kernel.** perf uses the host's kernel, but its version comes from the container's distro. Compare `perf --version` with `uname -r` on the host. With a mismatch perf may still start, but events can be missing or wrong, so use the host's own perf for results that matter.
- **Allow access.** Add `--cap-add PERFMON`, which needs a Linux 5.8 or newer host and a recent Docker. On older ones use `--cap-add SYS_ADMIN`.
- **`perf_event_paranoid`.** Without either capability, the host needs a low enough setting, e.g. `sysctl kernel.perf_event_paranoid=-1`. That alone is not enough in Docker, whose default seccomp profile blocks `perf_event_open` without one of those capabilities. It would also need a custom profile or `--security-opt seccomp=unconfined`, so prefer `PERFMON`.
- To profile processes outside the container, also add `--pid host`.
