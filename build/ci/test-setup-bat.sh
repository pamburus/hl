#!/usr/bin/env bash

set -euo pipefail

test_dir=$(mktemp -d)
trap 'rm -rf "$test_dir"' EXIT
python=${PYTHON:-$(command -v python3)}
export PATH="$test_dir:/usr/bin:/bin"
install_count="$test_dir/install-count"
export install_count

cat > "$test_dir/sudo" <<'EOF'
#!/bin/sh
exec "$@"
EOF
cat > "$test_dir/apt-get" <<'EOF'
#!/bin/sh
printf 'install\n' >> "$install_count"
EOF
cat > "$test_dir/batcat" <<'EOF'
#!/bin/sh
exit 0
EOF
chmod +x "$test_dir/sudo" "$test_dir/apt-get" "$test_dir/batcat"
rm "$test_dir/batcat"

"$python" contrib/bin/setup.py bat
test "$(wc -l < "$install_count" | tr -d ' ')" = 1

# Debian and Ubuntu install the executable as batcat. Once it exists, setup must not install it again.
touch "$test_dir/batcat"
chmod +x "$test_dir/batcat"
"$python" contrib/bin/setup.py bat
test "$(wc -l < "$install_count" | tr -d ' ')" = 1

# The changes recipe must select the same executable.
selected=$(command -v bat || command -v batcat)
test "$selected" = "$test_dir/batcat"
printf '# change\n' | "$selected" -l md --paging=never

echo 'setup bat checks passed'
