# UI guidelines

cast2md shares its look with [vimmary](https://github.com/meltforce/vimmary). Tokens and components live in `src/cast2md/static/cast2md.css`: the first part follows vimmary's stylesheet, the section "cast2md" adds what only this app needs. The server's pages and the transcriber node's use the same file, icons and `cast2md.js`.

## Page pattern

1. `.page-head`: a mono label, the title, and the status line at the right. The heavy rule below it is the only one on the page.
2. A main column with a rail to its right. The rail holds figures, filters and secondary actions, and moves below or above the main column on a phone.
3. Sections open with a mono label whose hairline runs to the right edge. Rows are separated by hairlines, not boxed into cards.

Queue and Status are part of the main navigation. Settings, RunPod and the API docs sit behind the button at the right of the header.

## Type

| Token | Use |
| --- | --- |
| `--font-display` (Libre Franklin) | Titles |
| `--font-ui` (Inter) | Controls, labels, metadata |
| `--font-read` (Source Serif 4) | Transcripts, descriptions, show notes |
| `--font-mono` | Section labels, timestamps, counts |

## Color

Use tokens only; every color has a counterpart for the dark theme. The accent marks links, the count of open jobs, failures and destructive actions. States are told apart by icon and word, never by a hue of their own.

## Buttons

| Class | Use |
| --- | --- |
| `.btn .btn-primary` | The page's main action, at most one |
| `.btn` | Everything else |
| `.menu-item.is-danger` | A destructive action, inside a menu |

Links navigate and buttons act. A destructive action asks for confirmation in the page's own dialog, never through `window.confirm`.

## Responsive behavior

The only breakpoint is 768 px. Below it the navigation becomes the tab bar at the bottom, tables turn into blocks (`data-label` names each cell), and controls are at least 44 px high.
