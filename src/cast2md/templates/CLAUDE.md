# Web UI

`docs/development/ui-guidelines.md` has the design rules. What the code does not
show at a glance:

- `static/cast2md.js` wires pages through attributes: `data-action="DELETE /api/…"`
  sends the request and reloads; `data-confirm`, `data-confirm-title`,
  `data-confirm-button` and `data-danger` put a dialog in front of it.
  `data-menu` opens a menu, `data-dialog` a dialog. Use these before writing a
  handler.
- The node UI (`src/cast2md/node/templates/`) imports `_icons.html` from here
  and loads the same stylesheet and script. A template it imports must not use
  the server's filters or globals.
- **"queued" is not an episode state.** An episode keeps its state until a
  worker starts the job; the page derives "queued" from the open job.
  `feed_detail.html` keeps the earlier state in `data-queued-from`, so that a
  poll does not take the chip away again.
- The feed page polls `/api/episodes/{id}` for the rows that have a job, not
  the episode list: the list is paginated differently.
- The button labels of an episode exist twice, in `views.py` (first render) and
  in `ACTIONS` in `feed_detail.html` (after a poll).
- "Download audio", "Retry" and "Get all transcripts" call `/process`: audio
  first, then transcription. Only "Look for a transcript" on the episode page
  calls `/transcript-download`.
