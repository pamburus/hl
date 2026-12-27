"""The forms in which files name their dependencies, for the merge helper and the check of its merges."""

import re

RUNNER = re.compile(
    r"""(?P<prefix>[ \t]*(?:- )?(?:runs-on|os):[ \t]+(?P<quote>["']?)(?P<name>ubuntu|macos|windows)-)"""
    r"(?P<version>[0-9]+(?:\.[0-9]+)*)(?P<suffix>(?P=quote)[ \t]*(?:\#[^\r\n]*)?(?:\r?\n)?)"
)
SCRIPT_METADATA = re.compile(r"(?m)^# /// script\r?\n((?:^#(?: .*|)\r?\n)*?)^# ///\r?$")
DEPENDENCIES = re.compile(r"""^[ \t]*(?:dependencies|"dependencies"|'dependencies')[ \t]*=[ \t]*\[""")
TOML_ARRAY_TOKEN = re.compile(
    r"\#[^\r\n]*|(?P<multiline>\x22{3}|\x27{3})|"
    r""""(?:\\[^\r\n]|[^"\\\r\n])*"|'[^'\r\n]*'|\]"""
)
PYTHON_REQUIREMENT = re.compile(
    r"""(?P<quote>["'])(?P<name>[a-zA-Z0-9_.-]+(?:\[[a-zA-Z0-9_,.-]+\])?)[ \t]*==[ \t]*"""
    r"""(?P<version>[^"'\s;]+)(?:[ \t]*;[^"']*)?(?P=quote)"""
)
ACTION = re.compile(
    r"""(?P<prefix>[ \t]*(?:- )?uses:[ \t]+(?P<quote>["']?)(?P<name>[\w.-]+/[\w./-]+)@)"""
    r"""(?P<ref>[^\s#'"]+)(?P=quote)"""
    r"(?:(?P<comment>[ \t]+\#[ \t]+)(?P<annotation>[^\s#]+))?(?P<suffix>[ \t]*(?:\r?\n)?)"
)
ACTION_DIGEST = re.compile(r"[a-fA-F0-9]{40}")
ANNOTATED_TOOL = re.compile(
    r"[ \t]*# renovate: datasource=(?P<datasource>[a-z-]+) depName=(?P<name>[^\s]+)"
    r"(?: (?:packageName|package)=[^\s]+)?(?: extractVersion=[^\s]+)?[ \t]*\r?\n"
)
QUOTED_VERSION = re.compile(
    r"""(?P<prefix>[ \t]*(?:"version"|[A-Z][A-Z0-9_]*)[ \t]*[:=][ \t]*(?P<quote>["']))"""
    r"""(?P<version>[^\s"']+)(?P<suffix>(?P=quote),?[ \t]*(?:\#[^\r\n]*)?(?:\r?\n)?)"""
)
CARGO_TABLE = re.compile(r"^[ \t]*\[([^\[\]]+)\][ \t]*(?:#.*)?$")
CARGO_KEYS = frozenset(("dependencies", "dev-dependencies", "build-dependencies"))
CARGO_ASSIGNMENT = re.compile(r"^[ \t]*(?P<name>[A-Za-z0-9_-]+)[ \t]*=[ \t]*(?P<value>.*)$")
CARGO_BOUND = re.compile(r"(0|[1-9][0-9]*)(?:\.(0|[1-9][0-9]*))?(?:\.(0|[1-9][0-9]*))?(-[0-9A-Za-z.-]+)?")
CARGO_REQUIREMENT = re.compile(r"""(?P<quote>["'])(?P<operator>[~^=]?)[ \t]*(?P<version>[0-9A-Za-z.-]+)(?P=quote)""")
SHORT_ACTION_TAG = re.compile(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*))?")
