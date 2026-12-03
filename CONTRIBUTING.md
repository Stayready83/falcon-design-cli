# Contributing to Falcon Design CLI

Thanks for helping! Bug reports, feature requests, layout data for other screens or machines, and code are all welcome.

## Ask for something / report a problem
Open an [issue](https://github.com/Stayready83/falcon-design-cli/issues/new/choose) and pick **Bug report** or **Feature request**. Please include:
- Windows version, Windows display scaling (e.g. 150%), screen resolution
- Falcon Design Space version, machine and laser module
- The exact command you ran and its JSON output (remove anything personal)

## Make a change yourself
1. **Fork** this repo (button at the top right of GitHub), then clone your fork:
   ```powershell
   git clone https://github.com/<you>/falcon-design-cli.git
   cd falcon-design-cli
   pip install -e .
   ```
2. Create a branch: `git checkout -b my-change`
3. Edit, then test against a **scratch project** in Falcon, never a real job:
   - `falcon-cli --help` still works
   - `falcon-cli project-info some.fds`, `open`, `read layers` behave as expected
   - anything touching the GUI: try `--dry-run` / screenshots first
4. Commit and push to your fork, then open a **Pull Request** here. Describe what changed and how you tested it.

## Ground rules
- **Keep the safety guard.** Anything that can move, focus or fire the laser, or start a job, must require `--allow-machine`. PRs that weaken this won't be merged.
- **No personal data.** Never commit `.fds` projects, camera images, screenshots with names/QR codes/account pictures, or personal paths.
- Keep commands printing JSON and keep existing commands backward compatible.
- Screen-position data (`fast.py` `BUTTONS`/`COL`/`PANEL`, `safety.json`) should say which scaling/resolution it was measured at.
