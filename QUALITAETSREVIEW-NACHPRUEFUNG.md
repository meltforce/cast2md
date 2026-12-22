# Nachprüfung von cast2md 2026.12.0

**Geprüft wurde der GitHub-Stand von main bei `16e8d5b351568dadd401bff17bb67f317db607d1`.** Das erste Review bezog sich auf [Commit 7c4cd9b](https://github.com/meltforce/cast2md/commit/7c4cd9ba78167e76403263d89f930c8f56227f75). Die Nachprüfung lief in einem separaten Git-Arbeitsverzeichnis. Alle Zeilenangaben beziehen sich auf den neuen Stand, Python-Pfade auf `src/cast2md/`.

**Urteil gemäß REVIEW.md — `request_changes` für den verteilten Betrieb.** Alle neun ursprünglichen Fehlerfälle sind im neuen Stand adressiert. Die zugehörigen Regressionstests bestehen. Vier zusätzliche, reproduzierte Fälle zeigen Grenzen der Korrekturen. Am dringendsten ist die Annahme eines bereits abgeschlossenen Auftrags, die ein neueres Transkript überschreiben kann. Die vier Befunde sind keine Aussage darüber, wann die Fehler eingeführt wurden.

## Was aus dem ersten Review erledigt ist

| ID | Ergebnis der Nachprüfung | Änderung und Test unter tests/ |
|---|---|---|
| Q1 | IDs trennen neue Pfade. Gemeinsame Altdateien bleiben beim Umbenennen und Löschen erhalten. | #13 · test_episode_files.py |
| Q2 | Fehlende, leere oder unlesbare Transkripte verhindern die Audiolöschung. | #13 · test_episode_files.py |
| Q3 | Zwei gleichzeitig anfragende Nodes erhalten nur eine Zusage. Auch der Wettbewerb mit dem lokalen Worker ist abgedeckt. Die spätere Freigabe bleibt fehleranfällig. | #12 · test_job_ownership.py |
| Q4 | Der Neustart erkennt lokale Jobs und entfernt verwaiste Zuweisungen. Ein erneuter Versuch ist nach der Wartezeit verfügbar. Für laufende Jobs bleibt N2 offen. | #12 · test_job_ownership.py |
| Q5 | Schon der erste Start führt die Migrationen aus. Das Upgrade behandelt aktive Duplikate vor dem Indexaufbau. | #14 · test_init_db.py |
| Q6 | Der Einzelversuch meldet Konflikte. Der Sammelversuch überspringt kollidierende Jobs und verarbeitet die übrigen. | #12 · test_job_ownership.py |
| Q7 | Die Stichwortsuche liefert alle Seiten. Die hybride Suche verwendet ein festes Fenster von 200 Kandidaten pro Quelle. Ihre Trefferzahl bezieht sich auf dieses Fenster. | #15 · test_search_modes.py |
| Q8 | Die semantische Suche meldet Ausfälle. Der Hybridmodus weist den Wechsel auf Stichwortsuche aus. Auch die Rangfolge wird mit Testvektoren geprüft. | #15 · test_search_modes.py |
| Q9 | Die Nachindexierung läuft im Hintergrund, verarbeitet Blöcke und toleriert parallele Einplanung. Bestehende, aber veraltete Vektoren bleiben ein Problem. | #16 · test_embedding_backfill.py |

## Vier zusätzliche Befunde

### N1 · Hoch · Alter Abschluss überschreibt ein neueres Transkript

`api/nodes.py:480–506` · `db/repositories/job.py:433–445` · `storage/episode_files.py:81–90`

**Versuch.** Node B schloss Job 2 ab. Über `queue_retranscribe` entstand Job 4 für dieselbe Episode. B schloss auch diesen Job ab. Anschließend wurde für den bereits abgeschlossenen Job 2 erneut ein Ergebnis eingereicht. Die Routenfunktion meldete „Job completed successfully“. In der Datei stand danach wieder „Old transcript.“ anstelle des neuen Texts.

**Ursache.** Der abgeschlossene Job behält seine Node-ID. Die Route vergleicht den Besitzer, prüft aber vor dem Schreiben weder den laufenden Status noch die Gültigkeit des Versuchs. Die Sperre der Episode verhindert gleichzeitiges Schreiben, lässt aber ein später eingereichtes altes Ergebnis zu.

**Abnahme.** Vor jeder Änderung an Datei, Index oder Episode den laufenden Versuch atomar reservieren. Job-ID, Besitzer und eine je Vergabe neue Versuchskennung prüfen. Wiederholte Abschlüsse dürfen keinerlei Inhalte ändern. Der Regressionstest muss nach obiger Reihenfolge Dateiinhalt, Modell und Suchindex des neueren Auftrags bestätigen. Gleiche Prüfungen für Fehler- und Embedding-Meldungen vorsehen.

### N2 · Hoch · Remote-Timeout vergibt laufende lokale Arbeit erneut

`distributed/coordinator.py:182–190` · `db/repositories/job.py:237–282,433–445` · `worker/manager.py:340–353,448–456`

**Versuch.** Einen lokal übernommenen Transkriptionsjob auf 31 Minuten Laufzeit und 91 Prozent Fortschritt gesetzt. Bei 30 Minuten Timeout lieferte `reclaim_stale_jobs` das Ergebnis `(1, 0)`. Node A erhielt denselben Job. Der verspätete lokale Abschluss setzte ihn auf `completed`, obwohl als Besitzer A eingetragen war.

**Ursache.** Im verteilten Betrieb zählt auch der Wert `local` als zugewiesener Node. Die automatische Rückholung prüft die Startzeit und ignoriert den Fortschritt. Der lokale Abschluss aktualisiert nur anhand der Job-ID. Die Korrektur des Neustarts greift hier nicht.

**Abnahme.** Lokale Aufträge in beiden Zweigen der Remote-Rückholung ausschließen. Für Remote-Arbeit eine überprüfbare Lebensdauer pro Versuch einführen. Im Test müssen ein aktiver lokaler Job erhalten bleiben, ein tatsächlich abgelaufener Remote-Job erneut verfügbar sein und ein verspäteter Abschluss ohne Wirkung bleiben.

### N3 · Hoch · Ein verspäteter Heartbeat gibt einen frischen Auftrag frei

`node/worker.py:288–307,494–508` · `api/nodes.py:278–286` · `db/repositories/job.py:204–235`

**Versuch.** Zuerst eine leere Liste der von A gehaltenen Aufträge erstellt. Danach erhielt A Job 2. Erst anschließend wurde die zuvor erstellte Statusmeldung verarbeitet. Sie setzte Job 2 sofort auf `queued`. B erhielt ebenfalls Job 2. Die Reihenfolge wurde gezielt hergestellt, ohne zufälliges Netzwerk-Timing vorauszusetzen.

**Ursache.** Heartbeat und Vorabruf laufen getrennt. Der Server vergleicht die ältere Liste mit allen zum Empfangszeitpunkt zugewiesenen Jobs und gibt fehlende Einträge sofort frei. Eine atomare Erstvergabe schützt diesen späteren Übergang nicht.

**Abnahme.** Eine fehlende ID nur dann als Freigabe werten, wenn die Statusmeldung die betreffende Vergabe bereits kennen konnte. Dafür kann der Server die Vergaben pro Node nummerieren und sich den zuletzt gesehenen Stand bestätigen lassen. Die Freigabe zusätzlich an Besitzer, Versuch und laufenden Status binden. Testfälle für verspätete Meldungen und einen echten Node-Neustart kombinieren.

### N4 · Mittel · Remote-Transkripte fehlen im Vektorindex oder behalten alte Vektoren

`api/nodes.py:491–511` · `worker/manager.py:452–456,754–790` · `search/repository.py:107–141` · `db/repositories/job.py:370–381`

**Versuch.** Nach erfolgreichem Remote-Abschluss gab es keinen Embedding-Auftrag. Der manuelle Nachlauf erzeugte einen. Für den zweiten Versuch wurde ein alter Testvektor bei Sekunde 100 hinterlegt und eine erneute Transkription regulär angefordert. Das neue Transkript enthielt nur ein Segment ab Sekunde 0. Der alte Vektor blieb gespeichert. Es gab keinen offenen Embedding-Auftrag und der manuelle Nachlauf erzeugte diesmal null Jobs.

**Ursache.** Der lokale Worker plant Embeddings ein. Der Remote-Abschluss erneuert nur den Volltextindex. Die Nachindexierung überspringt Episoden, sobald irgendein Vektor vorhanden ist. Bei einer erneuten Transkription hilft daher auch ein Neustart unter Umständen nicht.

**Abnahme.** Für lokale und entfernte Ergebnisse dieselbe Abschlusslogik verwenden. Bei geändertem Inhalt alte Vektoren invalidieren und genau einen Auftrag für die aktuelle Transkriptversion einplanen. Verspätete Ergebnisse für alte Versionen verwerfen. Ein Test mit geänderten Zeitstempeln muss zeigen, dass der alte Treffer verschwindet und der neue ohne Neustart auffindbar wird.

## Prüfung und Grenzen

- `LINT_BASE_REF=7c4cd9b scripts/lint` bestand einschließlich Ruff, Formatprüfung von 117 Dateien, Migrationsvergleich, Shelltests und Paketbau.
- `HF_HUB_OFFLINE=1 scripts/test` mit eigener Testdatenbank unter PostgreSQL 17.12 und pgvector 0.8.0 ergab **279 bestanden, 5 übersprungen, 0 fehlgeschlagen**. Die fünf übersprungenen Tests in `tests/test_semantic_search.py` benötigen das lokal fehlende Modell `paraphrase-multilingual-MiniLM-L12-v2`.
- N1 bis N4 wurden separat mit einer frischen Datenbank, temporären Dateien und direkten Aufrufen der Routen- und Repository-Funktionen geprüft. Für N2 wurde die Uhrzeit des Jobs in der Datenbank zurückgesetzt, für N3 die Nachrichtenreihenfolge vorgegeben. Die Versuche belegen mögliche Zustände, keine Häufigkeit im Produktivbetrieb.
- Die Nachprüfung umfasste keine erneuten Browser-, Docker-Rollback-, GPU- oder Live-Node-Tests. Der Anwendungs- und Testcode blieb unverändert. Die vier zusätzlichen Szenarien sind noch nicht Bestandteil der Testsuite.

**Reihenfolge für die nächste Änderung.** Zuerst N1 bis N3 gemeinsam absichern, damit jede Zustandsänderung zum aktuellen Versuch gehört. Danach N4 mit demselben Versionsprinzip für Transkripte und Vektoren lösen.
