#!/bin/bash
set -euo pipefail

nix_args=(
	--file "$CI_PROJECT/.github/nix"
	--argstr owdSrc "$PWD/owd" --argstr ellSrc "$PWD/ell"
	--argstr system "$CI_ARCH-linux" --argstr cc "$CI_CC"
	--argstr libc "$CI_LIBC" --arg sanitizers "$CI_SANITIZERS"
	--argstr series "$CI_SERIES" --argstr suite "$CI_SUITE"
	--argstr medium "$CI_MEDIUM"
)

# Require cached kernels and toolchains before building the driver.
nix eval "${nix_args[@]}" cachedInputs --json \
	--option allow-import-from-derivation false |
	tee .ci-logs/cached-inputs.json |
	jq -er '.[]' | nix copy --from https://cache.nixos.org --stdin

# All placements on this runner share the same kernel and toolchains.
read -r -a modes <<< "${CI_MODES:-}"
for mode in "${modes[@]:-}"; do
	logs=".ci-logs${mode:+/$mode}"
	link=".ci-driver${mode:+-$mode}"
	mkdir -p "$logs"
	nix build "${nix_args[@]}" --argstr scheduling "$mode" driver \
		--out-link "$link" -L 2>&1 | tee "$logs/build.log"
	driver=$(readlink -f "$link")
	nix path-info --recursive --json "$driver" > "$logs/closure.json"
done
