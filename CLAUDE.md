# CLAUDE.md

## Token saving
- Never read whole directories or large files unless asked; use grep or targeted line reads.
- Edit with minimal diffs; never rewrite unchanged parts of a file.
- Follow `.claudeignore`: never inspect image, font, lock, build or log files.
- Before creating a new component/route, match the structure of existing files.
