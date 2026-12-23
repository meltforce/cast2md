# cast2md · Zweite Nachprüfung der Jobvergabe und Suche

**Stand** · [49dbb65](https://github.com/meltforce/cast2md/commit/49dbb653483c520b2a1fd9982946b24191f64683) auf main · [Änderungen gegenüber 16e8d5b](https://github.com/meltforce/cast2md/compare/16e8d5b...49dbb65) · PRs #18 und #19

**Urteil gemäß REVIEW.md — request_changes.** Die vier ursprünglichen Abläufe aus der [ersten Nachprüfung](https://github.com/meltforce/cast2md/blob/0c02ed8545bbf4f0feaaf049b4ee3ae1474b54f2/QUALITAETSREVIEW-NACHPRUEFUNG.md) sind jetzt durch erfolgreiche Tests abgedeckt. Die wichtigste verbleibende Lücke betrifft die erneute Vergabe derselben Job-ID an denselben Worker. Dabei kann ein veraltetes Ergebnis den neuen Versuch abschließen. Auch zwei lokale Worker können diesen Fehler auslösen.

## Stand der vier Befunde

| Befund | Bewertung | Nachweis |
|---|---|---|
| N1 · Verspäteter Abschluss | Teilweise behoben | Ein abgeschlossener Job lehnt Wiederholungen mit 409 ab. Datei, Modell und Index bleiben erhalten. Bei erneuter Vergabe derselben ID an denselben Node greift dieser Schutz nicht. |
| N2 · Remote-Timeout für lokale Arbeit | Behoben | Die Rückholung lässt lokale Jobs aller Typen in Ruhe. Der Test für veraltete lokale Ergebnisse prüft auch den Wechsel zu einem Remote-Node. |
| N3 · Verspäteter Heartbeat | Ursprünglicher Fall behoben | Eine einzelne unvollständige Meldung gibt einen Auftrag nicht mehr frei. Zwei aufeinanderfolgende Meldungen ohne dieselbe Zuweisung lösen die Freigabe aus. Die Logik prüft dabei den Vergabezeitpunkt. |
| N4 · Vektoren nach Remote-Transkription | Teilweise behoben | Neue Transkripte lösen eine Neuberechnung aus. Alte Vektoren werden entfernt. Lücken bestehen bei erneuter Vergabe sowie bei der Korrektur von Altdaten. |

Die zugehörigen Tests stehen in `tests/test_job_ownership.py:274–467`, `tests/test_transcript_embeddings.py` und `tests/test_embedding_backfill.py:88–121`. Der entfernte Test zur Rückholung lokaler Arbeit prüfte das überholte Verhalten. Ein neuer parametrisierter Test deckt die korrigierte Regel ab.

## Reproduzierte Restprobleme

### R1 · Hoch · Der Server kann zwei Versuche desselben Workers verwechseln

Drei Zusatztests zeigen dieselbe Ursache. Alle Pfade in diesem Abschnitt beziehen sich auf `src/cast2md/`.

| Versuch | Beobachtung |
|---|---|
| Transkription zurücksetzen und vom selben Node erneut übernehmen lassen. Das alte Ergebnis zuerst senden. | HTTP 200 für das alte Ergebnis und 409 für das aktuelle. Die Datei enthält den alten Text. |
| Während der Vektorberechnung ein neues Transkript speichern. Denselben Node die Vektorarbeit erneut übernehmen lassen, erst dann das alte Ergebnis liefern. | Wieder 200 und 409. Die semantische Suche lieferte Sekunde 100 mit leerem Text, obwohl das neue Segment bei 0 begann. Der Nachlauf plante keinen weiteren Job ein. |
| Eine lokale Berechnung anhalten, das Transkript ersetzen und die neue Arbeit lokal übernehmen. Danach die erste Berechnung fortsetzen. | Der erste Worker setzte den zweiten Versuch auf completed, bevor der zweite sein Ergebnis gespeichert hatte. |

**Ursache.** `db/repositories/job.py:212–251` erlaubt bei der Sperre eine Prüfung von `claimed_at`. Der Abschluss übergibt nur Job-ID und Besitzer. `renew_embedding` verwendet dieselbe Job-ID erneut und setzt sogar den Versuchszähler zurück (Zeilen 432–466). Beide lokalen Verarbeitungspfade treten als `local` auf (`worker/manager.py:222–252,321–353,667–678`). Der bisherige Test in `tests/test_transcript_embeddings.py` liefert die alten Vektoren vor der erneuten Vergabe. Erst der vertauschte Ablauf macht die Lücke sichtbar.

**Empfehlung.** Bei jeder Übernahme eine eigene Vergabekennung erzeugen und an lokale Worker und Nodes weiterreichen. Abschluss, Fehler, Fortschritt und Freigabe müssen sie zusammen mit Besitzer und Status unter der Datenbanksperre prüfen. Den Versuchszähler allein dafür nicht verwenden. Für ältere Nodes die Einführung ausdrücklich planen. Bei Transkriptwechseln zusätzlich eine neue Job-ID oder Transkriptversion verwenden. Die drei Tests müssen anschließend den aktuellen Versuch unberührt lassen und nur dessen Ergebnis zulassen.

### R2 · Mittel · Ein vorübergehender Embedding-Fehler lässt eine fertige Episode auf failed stehen

**Versuch.** Nach erfolgreicher Remote-Transkription den Embedding-Auftrag mit einem vorübergehenden Modellfehler und `retry=True` zurückmelden. Nach Ablauf der simulierten Wartezeit denselben Auftrag erfolgreich abschließen. Beide Anfragen lieferten 200. Der Episodenstatus wechselte von completed auf failed und blieb nach dem Erfolg dort.

**Ursache und Korrektur.** `node/worker.py:871–901` nutzt für Embeddings den allgemeinen Fehlerpfad. `api/nodes.py:594–619` markiert dabei die Episode unabhängig vom Jobtyp als fehlgeschlagen. Der erfolgreiche Embedding-Abschluss in Zeilen 786–804 korrigiert das nicht. Bei EMBED ausschließlich Jobstatus und Indexierungsfehler aktualisieren. Der Transkriptionsstatus muss selbst bei endgültigem Ausfall der Vektorerzeugung erhalten bleiben. Das Problem betrifft auch die Nachindexierung, die nur abgeschlossene Episoden auswählt.

### R3 · Mittel · Alte Vektoren mit gleichen Zeitstempeln bleiben unerkannt

**Versuch.** Einen Vektor mit Erstellungszeit vor Migration 20 simuliert. Den Text in Datei und Volltextindex geändert und die Segmentgrenzen bei 100 und 130 Sekunden belassen. Der Nachlauf erzeugte null Aufträge, obwohl der vorhandene Vektor zum alten Text gehörte.

**Ursache und Korrektur.** `db/repositories/job.py:468–516` erkennt abweichende Zeitgrenzen, prüft aber den gespeicherten Text-Hash nicht. Die Lücke betrifft bereits inkonsistente Altbestände. Für diese Daten einmalig auch die Text-Hashes mit derselben Normalisierung wie bei der Indizierung vergleichen oder betroffene Bestände kontrolliert neu berechnen. Ein zweiter Lauf nach erfolgreicher Reparatur sollte keine Arbeit erzeugen.

## Prüfnachweis

- Die bestehende Suite ergab **300 bestanden, 5 übersprungen, 0 fehlgeschlagen**. Beim letzten Review bestanden 279 Tests. Die fünf übersprungenen Tests benötigen das lokal fehlende Modell paraphrase-multilingual-MiniLM-L12-v2.
- `LINT_BASE_REF=16e8d5b scripts/lint` bestand einschließlich Ruff, Formatprüfung von 118 Dateien, Migrationsprüfung, Shelltests und Paketbau. Auch `git diff --check 16e8d5b HEAD` war sauber.
- **Fünf separate Zusatztests schlugen an den beschriebenen fachlichen Erwartungen fehl.** Die ersten drei betreffen R1, die übrigen R2 und R3. Die Testdatei liegt außerhalb des Repositorys. Sie nutzt vorhandene Fixtures, den FastAPI-Testclient, kontrollierte Thread-Reihenfolgen und synthetische Vektoren.
- Getestet wurde mit isolierten Datenbanken unter PostgreSQL 17.12 und pgvector 0.8.0. Der Test für R3 bildet einen Altbestand nach. Ein vollständiges Upgrade einer produktiven Datenbank, Browser-, GPU- und Live-Node-Tests waren nicht Teil der Prüfung.

### Zusatztests wiederholen

Im Checkout von 49dbb65 nach Installation der Entwicklungsabhängigkeiten ausführen. **TEST_DATABASE_URL muss auf eine entbehrliche Testdatenbank zeigen. Die Fixtures leeren die Inhaltstabellen.** Den Python-Code aus dem Anhang außerhalb des Checkouts als `test_review_49dbb65.py` speichern und den Pfad im Befehl gegebenenfalls anpassen.

```bash
HF_HUB_OFFLINE=1 .venv/bin/python -m pytest -p tests.conftest -q --tb=short /workspace/test_review_49dbb65.py
```

Zuerst R1 beheben, da sonst auch frisch berechnete Vektoren wieder überschrieben werden können. Danach R2 absichern und die einmalige Datenkorrektur aus R3 prüfen.

## Anhang · Fünf Regressionstests für 49dbb65

```python
"""Regression cases for cast2md 49dbb65. Use only a disposable TEST_DATABASE_URL.

From the project root, with the file outside the repository:
.venv/bin/python -m pytest -p tests.conftest /workspace/test_review_49dbb65.py
"""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event

from cast2md.db.models import EpisodeStatus, JobStatus, JobType
from cast2md.storage.episode_files import store_transcript
from cast2md.worker.manager import WorkerManager
from tests.test_transcript_embeddings import NEW, OLD, VECTOR, semantic_hits

pytest_plugins = ["tests.test_transcript_embeddings"]


def test_reassigned_transcription_rejects_previous_attempt(node, job_repo, sample_episode):
    job = job_repo.create(sample_episode.id, JobType.TRANSCRIBE)
    first = node.post("node/claim").json()
    assert job_repo.force_reset(job.id)
    second = node.post("node/claim").json()
    assert first["job_id"] == second["job_id"] == job.id
    old = node.post(f"jobs/{job.id}/complete", transcript_text=OLD)
    current = node.post(f"jobs/{job.id}/complete", transcript_text=NEW)
    assert (old.status_code, current.status_code) in {(403, 200), (409, 200)}


def test_reassigned_embeddings_reject_previous_attempt(node, job_repo, sample_episode, search_repo):
    node.transcribe(job_repo, sample_episode.id, OLD)
    previous = node.start_embedding()
    node.transcribe(job_repo, sample_episode.id, NEW)
    current = node.start_embedding()
    codes = node.finish_embedding(*previous), node.finish_embedding(*current)
    assert codes in {(403, 200), (409, 200)}
    assert [t for t, _ in semantic_hits(search_repo)] == [0.0]


def test_two_local_workers_keep_only_current_vectors(
    db_conn, job_repo, sample_feed, sample_episode, monkeypatch, search_repo
):
    worker = WorkerManager.__new__(WorkerManager)
    ready, resume = Event(), Event()

    def paused_model(texts, *args, **kwargs):
        ready.set()
        assert resume.wait(20)
        return [VECTOR] * len(texts)

    store_transcript(db_conn, sample_feed, sample_episode, OLD, model="base")
    first = job_repo.claim_next_job(JobType.EMBED)
    with ThreadPoolExecutor(max_workers=1) as pool:
        with monkeypatch.context() as patch:
            patch.setattr("cast2md.search.embeddings.generate_embeddings_batch", paused_model)
            task = pool.submit(worker._process_embed_job, first.id, sample_episode.id)
            try:
                assert ready.wait(20)
                store_transcript(db_conn, sample_feed, sample_episode, NEW, model="base")
                second = job_repo.claim_next_job(JobType.EMBED)
                assert second is not None
            finally:
                resume.set()
            task.result(timeout=20)
    assert job_repo.get_by_id(second.id).status == JobStatus.RUNNING
    assert search_repo.get_embedding_count() == 0


def test_embedding_retry_preserves_episode(node, job_repo, episode_repo, sample_episode, db_conn):
    node.transcribe(job_repo, sample_episode.id, NEW)
    assert episode_repo.get_by_id(sample_episode.id).status == EpisodeStatus.COMPLETED
    job, _ = node.start_embedding()
    assert node.post(f"jobs/{job}/fail", error_message="model error", retry=True).status_code == 200
    db_conn.cursor().execute(
        "UPDATE job_queue SET next_retry_at=now()-interval '1 minute' WHERE id=%s", (job,)
    )
    db_conn.commit()
    assert node.finish_embedding(*node.start_embedding()) == 200
    assert episode_repo.get_by_id(sample_episode.id).status == EpisodeStatus.COMPLETED


def test_legacy_vector_with_identical_times_and_changed_text(
    node, job_repo, sample_episode, db_conn, episode_repo
):
    node.transcribe(job_repo, sample_episode.id, OLD)
    assert node.finish_embedding(*node.start_embedding()) == 200
    Path(episode_repo.get_by_id(sample_episode.id).transcript_path).write_text(
        "**[01:40]** Changed words with the same timestamps\n"
    )
    cursor = db_conn.cursor()
    cursor.execute(
        """UPDATE segment_embeddings SET created_at=(
        SELECT applied_at FROM schema_version WHERE version=20)-interval '1 day' WHERE episode_id=%s""",
        (sample_episode.id,),
    )
    cursor.execute(
        "UPDATE transcript_segments SET text='Changed words with the same timestamps' WHERE episode_id=%s",
        (sample_episode.id,),
    )
    db_conn.commit()
    assert job_repo.queue_missing_embeddings() == 1
```
