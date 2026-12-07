# The recipes are in the justfile. Each target runs a just recipe, the one of its name unless a comment says otherwise,
# so that make and just do the same, with the same tools.

.DEFAULT_GOAL := build

RECIPES := build build-release ci check-schema install install-man-pages install-versioned test bench usage clean \
	screenshots coverage skip-ignored no-skip-ignored platform

.PHONY: $(RECIPES) fmt check-fmt help

$(RECIPES):
	@just $@

# Formats only the Rust code, as the other formatters need Nix or Docker.
fmt:
	@just fmt-rust

check-fmt:
	@just fmt-check

help:
	@just --list
