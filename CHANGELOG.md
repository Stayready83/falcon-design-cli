# Changelog

## 0.5.0 (2026-12-15)
### Added
- `project-rotate FILE DEG`: rotate every shape in a project about the design centre (or `--about X Y`).
- `align-dots` / `align-place`: write a 3-dot scratch project to Frame against a real object (e.g. a card or coin), then centre a design on the aligned object.

## 0.4.1 (2026-12-05)
### Fixed
- `run-job`: the "Processing Confirmation" dialog was never found on some screens. The search area started at 30% of the window height, but the dialog title sits at about 29%. It now searches from 15% and waits up to 60 s, because Falcon needs 20+ s to plan jobs with hundreds of shapes.
- `run-job --follow` stopped immediately after the job started. Falcon logs `deviceState end` on every state change, including the start. A job now counts as ended only when progress reaches 100%, or when the machine returns to idle after progress has started.

## 0.4.0
- Project-file read/write, batch `run`, OCR verification, `camera`, `project-move`, guarded machine buttons and `run-job`.
