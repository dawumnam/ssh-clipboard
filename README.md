# SSH Clipboard

[![Tests](https://github.com/dawumnam/ssh-clipboard/actions/workflows/test.yml/badge.svg)](https://github.com/dawumnam/ssh-clipboard/actions/workflows/test.yml) · [MIT license](LICENSE)

Copy files in Finder and paste their **Linux paths** into a remote shell or Codex draft. Send files back with `mac-copy` and paste them into Finder. Screenshots, folders and text use the same SSH connection setup.

| What you want | On your Mac | On the Linux server |
| --- | --- | --- |
| Send files or folders | Select them in Finder and press **⌘C** | Press **⌘⌥V** in Ghostty with tmux, or use **tmux prefix → v** |
| Send a screenshot | Copy a screenshot to the clipboard, for example with **⌃⇧⌘4** | Use the same shortcut. Codex can turn the PNG path into an image attachment. |
| Bring a file back | In Finder, open the destination and press **⌘V** after the command completes | Run `mac-copy ./report.pdf` |
| Put an image in a Mac app | Paste into an image editor with **⌘V** | Run `mac-copy --image ./plot.png` |
| Work with text | Normal **⌘V** stays available | Run `git status --short \| mac-copy` to copy output, or `mac-paste` to read text |

A shortcut inserts shell-quoted paths at the cursor. You can edit the command or prompt before pressing Enter. In Codex, type `Review these files`, add a space and paste. A single screenshot can appear as `[Image #1]` directly in the unsent draft. Check that your session has permission to read the transferred paths.

## Install

Start on the **Linux machine**. It needs Python 3.9+, OpenSSH and an existing SSH route to a Mac you trust. The Mac needs a signed-in desktop session and Apple's Command Line Tools, including `/usr/bin/python3` 3.9+ and Clang. Install the tools with `xcode-select --install` on the Mac if needed.

The default SSH alias is `mac`. Verify the Mac's host key and set up authentication before installing. For a reverse SSH connection, keep the Mac's original SSH session open. The following check must succeed without a password prompt.

```sh
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes mac 'sw_vers -productName'
```

Clone and install from the Linux shell.

```sh
git clone https://github.com/dawumnam/ssh-clipboard.git
cd ssh-clipboard
./install.py --host mac --tmux --ghostty
~/.local/bin/mac-paste --check
```

Reload Ghostty on the Mac with **⌘⇧,**. In a tmux pane, try copying a small file and pressing **⌘⌥V**. For the default tmux prefix, **Ctrl+B** followed by **v** also works. Add `~/.local/bin` to your Linux PATH if needed.

- **Command line only** — Run `./install.py --host mac` without the two shortcut options.
- **Other terminals** — Add only `--tmux` for the prefix binding. Use tmux 3.4 or later.
- **Another Mac alias** — Replace `mac` with your SSH alias. The commands also accept `--host` or the `SSH_CLIPBOARD_HOST` environment variable.
- **Updates** — Pull the new version and repeat the same install command. Reinstalling reuses the existing shortcut blocks.

The installer copies the client and compiles a small AppKit helper on the Mac. Both installations live under `~/.local/share/ssh-clipboard`. The two Linux commands are symlinks in `~/.local/bin`. The checkout can be moved after installation. SSH configuration, credentials, editors and AI tool settings stay unchanged.

## Commands

```sh
# Send files and directories together to the Mac clipboard.
mac-copy 'draft 1.pdf' ./results

# Copy a PNG as a file for Finder or as pixels for another app.
mac-copy ./plot.png
mac-copy --image ./plot.png

# Copy and retrieve UTF-8 text, preserving newlines.
printf 'first\nsecond\n' | mac-copy
mac-paste > notes.txt

# Receive files in a new private subdirectory under an existing path.
mac-paste --into "$PWD"

# Give the next clipboard image a file name.
mac-paste --name diagram

# Get exact paths without parsing shell quoting.
mac-paste --json

# Test authentication, the protocol and the Mac binary without reading the clipboard.
mac-paste --check
```

The JSON response has a `kind` of `files`, `png` or `text`, a `paths` array and a `text` value. Text goes to stdout unchanged when redirected. Check the exit status before using results. Keep clipboard contents out of `eval`.

## How the connection works

```text
Ghostty ⌘⌥V  →  tmux on Linux  →  mac-paste  →  ssh mac  →  AppKit
                     ↑                                        │
              insert paths  ←  verified local copies  ←───────┘

Linux files  →  mac-copy  →  ssh mac  →  Mac copies  →  Finder clipboard
```

Each operation opens one SSH session. The Mac reader checks for file URLs first, then PNG or TIFF image data, then text. Files stream in chunks with per-file SHA-256 verification. A received folder keeps its directory structure, including hidden files and empty directories. After writing to the Mac, a separate process checks that the clipboard still holds the same data. The command fails if another copy supersedes it during verification. File modes, extended attributes, Finder tags and ACLs are not copied.

The optional Ghostty binding emits `CSI 99001~`. The tmux binding maps this to `User238` and runs the same action as prefix **v**. The shortcut applies in Ghostty, so use it in a pane with the matching tmux configuration. The client checks the target pane and foreground program before pasting, uses a temporary named tmux buffer and never sends Enter. Use normal **⌘V** for multiline text, tabs or other control characters.

## Privacy and limits

- Use a trusted account on each end. A server with unrestricted SSH access to your Mac can already run commands there. Treat the server and its SSH credentials accordingly. This tool adds no listener, scheduled job or clipboard watcher.
- Only a requested transfer reads the clipboard. File bytes and names travel over SSH's data streams. Review your selection, especially hidden files in directories. Rejecting symlinks, special files, unsafe names and directory traversal prevents unexpected copies.
- Staged files live under `$TMPDIR/ssh-clipboard-<uid>/clip-*` or the system temporary directory. Each transfer has its own folder, with directories private to the owner and files mode 0600. The `--into` option uses a private child of the destination. Duplicate top-level names get numbered suffixes.
- Files stay available after pasting. Move anything you need to keep, and remove temporary copies once the receiving app has finished using them. Removing the commands leaves your transferred files intact.
- A transfer allows up to 256 selected roots, 20,000 entries, 64 levels of nesting, 4 MiB of file metadata and 8 GiB of file data. Clipboard images are limited to 64 MiB of PNG data and text to 4 MiB. A transfer has a 30-minute timeout. Filesystems may enforce additional naming and path limits.

## Troubleshooting

| Symptom | Check |
| --- | --- |
| SSH connection failed | Run `ssh mac` from the Linux server. If needed, reopen the original connection from your Mac. Check the alias and verified host key. |
| Clipboard empty or access denied | Log in to the Mac desktop. Check clipboard access and whether the SSH account can read the selected files. Try a file in a temporary folder. |
| Shortcut does nothing | Try `mac-paste --check` and the tmux prefix followed by **v**. Reload Ghostty with **⌘⇧,**. Confirm the correct server has the binding with `tmux list-keys -T root User238`. |
| Transfer canceled | Keep the original pane active and wait for the paste before switching applications. Check for symlinks, conflicting names or files being modified. |
| File is visible in a prompt but cannot be opened | Use `mac-paste --into "$PWD"` in the intended workspace, then paste the printed path into the application. |

## Remove

Run `./install.py --uninstall` from the Linux checkout, then reload Ghostty. This removes the managed helper, client and shortcut blocks. Use `--local-only` with uninstall to leave a shared Mac installation in place. An edited shortcut block or an unrelated installation file requires manual review.

## Tests

Run `python3 -B -m unittest discover -s tests -v` from the checkout. The Linux tests run an attached tmux client in a private pseudo-terminal. The macOS tests compile the adapter against a separate named pasteboard. Tests use isolated home directories and sample data. See [the verification guide](TESTING.md) for a live round trip.
