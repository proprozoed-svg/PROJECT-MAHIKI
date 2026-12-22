# Install and upgrade

## Upgrading an existing install

1. Stop the server.
2. Run once: `python -m mahiki sign-journals`
   - Journal heads are now signed with the server key. Older installs have unsigned heads.
   - The command signs only journals whose hash chain matches. It reports any it refuses. Those need a look before the server will open them.
   - It refuses to run while the server holds the data folder lock.
3. Run `python -m mahiki doctor`. It should report the server key present and nothing unfinished.
4. Start the server again.

Until step 2 is done, the server refuses to open an unsigned journal, and `backup` refuses to back one up. Both say so and name the command.

## The server key

- Kept outside the data folder: `~/.config/mahiki/backup.key` on Linux, `~/Library/Application Support/mahiki/backup.key` on macOS, `%APPDATA%\mahiki\backup.key` on Windows. `MAHIKI_BACKUP_KEY` overrides the path.
- Created on the first start or first backup. Keep a recovery copy with `python -m mahiki backup key export`.
- Without it, old backups cannot be checked, and signed journals cannot be opened.
