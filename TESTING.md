# Verifying a release

## Automated checks

Run these checks from the root of a clean checkout.

```sh
python3 -B -m unittest discover -s tests -v
ruff check .
ruff format --check .
git diff --check
```

The Linux job runs both the oldest supported Python and a current interpreter. The macOS job checks both production and test builds of the native adapter. Platform-specific tests skip on the other operating system.

The CLI test double accepts only a test SSH name and fixed operations. The tmux tests exercise the Ghostty byte sequence and prefix binding using an attached terminal, check bracketed paste, and verify cancellation on a focus change. The native test build requires a unique private pasteboard. It cannot use the general clipboard.

## Live smoke test

Use a trusted disposable Mac and Linux account or save your clipboard first. These actions deliberately change the Mac clipboard. Install both sides, reload Ghostty, and run these commands in a Linux tmux shell.

```sh
mac-paste --check
work=$(mktemp -d)
mkdir -p "$work/data/empty directory"
printf 'clipboard check\n' > "$work/data/a file.txt"
printf 'hidden\n' > "$work/data/.hidden"
mac-copy "$work/data"
mac-paste --json --into "$work"
```

Compare the source and returned directories with `diff -r`. In Finder, press **⌘V** in an empty destination. Confirm that it receives the folder with its files and subdirectory.

1. In Finder, select two files with spaces and non-ASCII characters in their names. Press **⌘C**.
2. In a remote draft, press **⌘⌥V**. Check that both paths are local to the server and the draft remains editable.
3. Copy a screenshot to the Mac clipboard. Press the tmux prefix, then **v**. Verify the PNG in the received path or look for an image attachment in a Codex draft.
4. Run `mac-copy --image PATH.png` with that file. Paste it into an image editor on the Mac.
5. Run `printf 'one\ntwo\n' | mac-copy`, then `mac-paste`. Check that both lines survive.
6. Reinstall twice. Confirm only one managed block in each config. Run the uninstaller and compare both configs with their pre-installation contents.

Keep temporary files until all receiving apps have finished reading them. Clean up sample data on each machine after testing.
