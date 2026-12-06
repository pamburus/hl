#!/usr/bin/env bash

set -euo pipefail

test_dir=$(mktemp -d)
trap 'rm -rf "$test_dir"' EXIT
export PATH="$test_dir:$PATH"
export install_marker="$test_dir/installed"

cat > "$test_dir/rustup" <<'EOF'
#!/bin/sh
case "$*" in
    'toolchain list') printf '%s\n' "$installed_toolchain" ;;
    'run nightly cargo --version') test "$installed_toolchain" = nightly-x86_64-unknown-linux-gnu ;;
    'toolchain install nightly') touch "$install_marker"; exit "$install_status" ;;
    *) exit 1 ;;
esac
EOF
printf '#!/bin/sh\nexit 1\n' > "$test_dir/cargo"
chmod +x "$test_dir/rustup" "$test_dir/cargo"

installed_toolchain=nightly-x86_64-unknown-linux-gnu install_status=0 contrib/bin/setup.py build-nightly
if [[ -e "$install_marker" ]]; then
    echo 'Setup tried to reinstall the plain nightly toolchain' >&2
    exit 1
fi

status=0
installed_toolchain=nightly-2026-10-12-x86_64-unknown-linux-gnu install_status=42 \
    contrib/bin/setup.py build-nightly || status=$?
if [[ ! -e "$install_marker" || "$status" != 42 ]]; then
    echo 'Setup must install the plain nightly when only a dated nightly is present and propagate installation failure' >&2
    exit 1
fi
