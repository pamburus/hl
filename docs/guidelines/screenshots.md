# Refresh README images

[Back to contributing](../../CONTRIBUTING.md)

## Updating the README help and log screenshots

After changing CLI help or how hl shows logs by default, such as its default theme, run `just readme-help` and commit the updated files in `docs/assets/`: the help previews, the plain-text help and the log screenshots.
Run `just check-readme-help` to verify the assets the same way CI does.

## Updating the theme gallery

The README links to a gallery with a screenshot of each built-in theme, which is kept in [hl-extra](https://github.com/pamburus/hl-extra). The link names a commit of that repository, so that each version of hl shows the gallery that matches it. To update the gallery, for example after adding or changing a theme:

1. Prepare `extra/` for the branch you checked out.
   - If the checkout tracks `extra` as a submodule, initialize it with `git submodule update --init extra` and check out the gallery branch you want to update.
   - Otherwise, `just screenshots` clones `hl-extra` into the ignored `extra/` directory on first use. If the clone exists, update it to the latest `main` first.
2. Run `just screenshots` and inspect the changes in `extra/`. Push the gallery branch before removing the hl worktree, which removes the clone too.
3. Open a pull request with the changes in `extra/` in `hl-extra`.
4. Once it is merged, change the commit in the link in `README.md` to the one that landed on `main`.
