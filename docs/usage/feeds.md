# Feeds

## Feed List

![Feed List](../assets/images/feed-list.png)

The feeds page (`/feeds`) lists all subscribed podcasts with episode counts and transcript progress.

**Actions:**

- **Add feed** (in the header of every page) -- enter a podcast name, an RSS URL or an Apple Podcasts URL
- Click a feed to view its episodes

## Feed Detail

![Feed Detail](../assets/images/feed-detail.png)

Shows all episodes for a feed with status badges and action buttons.

**Episode Actions:**

| Episode Status | Button | Action |
|----------------|--------|--------|
| `new` | "Download audio" | Queues audio download, then transcription |
| `awaiting_transcript` | "Download audio" | Queues audio download, then transcription |
| `needs_audio` | "Download audio" | Queues audio download, then transcription |
| `audio_ready` | "Transcribe" | Queues Whisper transcription |
| `failed` | "Retry" | Queues download retry |
| `completed` | *(link)* | Opens episode detail |

**Batch Operations:**

- **Get all transcripts** -- queues audio download and transcription for all open episodes
- **Queue a range** -- by position in the feed or by date
- **Transcribe all** -- for episodes whose audio is already on the server

**Real-time Updates:**

The page polls for status updates every 3 seconds while jobs are in progress. Status badges and buttons update automatically.

## Episode Detail

![Episode Detail](../assets/images/episode-detail.png)

Shows full episode information with transcript viewer and manual action buttons.

**Available Actions (by status):**

| Status | Actions |
|--------|---------|
| `new` | "Look for a transcript", "Download audio" |
| `awaiting_transcript` | "Download audio" |
| `needs_audio` | "Download audio" |
| `audio_ready` | "Transcribe" |
| `completed` | "Delete audio" in the menu (if audio exists) |
| `failed` | "Retry" |

**Transcript Viewer:**

- Displays transcript with timestamps
- Timestamps are clickable (if audio player is available)
- Shows transcript source (Whisper, Podcast 2.0, Pocket Casts) and model used

## Feed Deletion

1. Open the menu on the feed detail page and choose "Delete feed"
2. Type "delete" in the confirmation dialog
3. Files are moved to trash (30-day recovery window)
4. Database records are deleted immediately

!!! warning
    Database records cannot be recovered from trash. Only files (audio, transcripts) are preserved for 30 days.
