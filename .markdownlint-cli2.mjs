// Use the index so local lint and CI select the same files, even when the
// worktree contains untracked drafts or generated files.
import { execFileSync } from "node:child_process";
import { statSync } from "node:fs";

const paths = execFileSync(
  "git",
  [
    "ls-files", "-z", "--cached", "--deduplicate", "--", "*.md",
    ":(exclude).agents/skills/speckit-*/**",
    ":(exclude).claude/skills/speckit-*/**",
    ":(exclude).github/agents/speckit.*",
    ":(exclude).github/prompts/speckit.*",
  ],
  { encoding: "utf8" },
).split("\0").filter(Boolean);

// The constitution is maintained here even though .specify is vendored.
const maintained = paths.filter(
  (path) => !path.startsWith(".specify/") || path === ".specify/memory/constitution.md",
);

export default {
  globs: maintained
    .filter((path) => statSync(path, { throwIfNoEntry: false })?.isFile())
    .map((path) => ":" + path),
};
