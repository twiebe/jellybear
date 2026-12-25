# Jellybear – Design

Stand: 2026-11-29. **Entschieden:** vom Owner freigegeben am 2026-11-29. Die mit „Vorschlag“ markierten Punkte gelten damit als Arbeitsgrundlage; der Builder darf sie begründet ändern.

Grundlage ist [evaluation.md](evaluation.md); die Inventare von Funktionen und Optionen stehen nur dort.

Markierung:

- **Entschieden** heißt: vom Owner festgelegt.
- **Vorschlag** heißt: vom Autor dieses Dokuments gesetzt. Der Owner prüft es; der Builder darf es begründet ändern.

---

## 1. Absicht

Jellybear ist ein Kodi-Add-on für Jellyfin mit der ID `plugin.video.jellybear` (**Entschieden**, endgültig, Owner 2026-11-29). Es ersetzt die Forks von jellyfin-kodi und JellyCon.

Die ID ändert sich nicht mehr. Grund: Kodi ordnet Add-on-Daten, Einstellungen, Plugin-Pfade in der Kodi-DB (`plugin://<id>/…`) und die Segment-Properties (`segments.provider`) dieser ID zu. Ein späterer Wechsel verwaist die synchronisierte Bibliothek.

Warum neu:

- Die Forks decken alles ab, aber mit rund 200 Optionen.
- jellyfin-kodi synchronisiert nur einen Server und hält globalen Zustand in Window-Properties. Ein fehlerhaftes Item stoppt dort den ganzen Sync.
- Beide setzen die ganze Kodi-DB zurück oder schreiben in fremde Zeilen (evaluation.md 3.12).

Jellybear behält, was sich in den Forks bewährt hat: die Kodi-SQL, die Randfälle im Reporting, die Segment-Logik und die Auth-Randfälle. Die Struktur ist neu und klein. Es soll nur Optionen geben, die ein normaler Nutzer versteht.

---

## 2. Ziele, Nicht-Ziele, Anti-Ziele

**Ziele** (entschieden):

- Filme, Serien, Musik und Musikvideos funktionieren.
- Hauptfall: Sync in die Kodi-Bibliothek. Alternative: Durchsuchen. Pro Bibliothek gibt es Synchronisieren, Durchsuchen oder Aus.
- Mehrere Verbindungen pro Kodi; eine Verbindung ist Server plus Benutzer.
- Leistung und Stabilität zuerst.
- Was geht, wirkt sofort.
- Bedienbarkeit und Feinschliff sind wichtiger als Funktionsbreite.
- Saubere Struktur: SOLID und Ports/Adapter, so weit es in einem Kodi-Add-on Sinn ergibt.
- Kleine erste Version, die der Owner installiert und testet, dann Schritt für Schritt.

**Nicht-Ziele** (entschieden):

- Pfadmodus (SMB/NFS) und Pfadersetzung, auch nicht später, außer der Owner fragt.
- Suche, Live-TV und Widgets im Browse-Modus.
- Server älter als Jellyfin 12.
- Optionen für Bildqualität von Postern und Personen. Das regelt `imageres` in Kodis `advancedsettings.xml`.

**Nicht-Ziele** (Vorschlag):

- MySQL/MariaDB als Kodi-DB.
- Theme-Medien, Fotos, Bücher, Heimvideos.
- „Nach dem Ansehen löschen“, Löschen am Server.
- Backup.
- Kodi-Sync-Queue-Plugin.

**Anti-Ziele** (entschieden):

- Keine Optionen für Sonderfälle von etwa 1 % der Nutzer. Sonderfälle werden erkannt und vorgeschlagen und stehen höchstens unter Erweitert.
- Kein Legacy-Ballast. Nichts wird übernommen, nur weil die Forks es haben.
- Jellybear ändert oder löscht nie fremde Zeilen in der Kodi-DB und setzt sie nie ganz zurück.

---

## 3. Rahmen

| Punkt | Festlegung | Status |
|---|---|---|
| Kodi | 21 (Omega, MyVideos131, MyMusic83) und 22 (Piers: 22.0a3 = MyVideos143/MyMusic84, 22.0rc2 = 150/84, Standard in kodi-dev; `master` = 151/85) | entschieden (Versionen); Adapter je Familie: Vorschlag |
| Jellyfin | nur 12.x, gegen die OpenAPI 12.x; keine Kompatibilitätsschicht | entschieden |
| Wiedergabe | nur HTTP | entschieden |
| Python | Sprachstand 3.8, getestet mit 3.11 und 3.14. Kodi 21 bringt 3.11 mit, der Kodi-22-Windows-Build 3.14. | Vorschlag |
| Abhängigkeiten | `script.module.requests`, `script.module.websocket`; kein `dateutil`, kein `six` | Vorschlag |
| Skin | Nightcity zuerst; der Segment-Vertrag steht in `/workspaces/nightcity-segments/docs/segments.md` | entschieden (Segment-Schnittstelle) |
| Forks | jellyfin-kodi und JellyCon bekommen keine Koexistenz-Härtung; das übernimmt Jellybear allein | entschieden |

Relevante Jellyfin-12-Fakten stehen in evaluation.md 3.11. Für den Bau zählen diese:

- Header `Authorization: MediaBrowser Client=…, Device=…, DeviceId=…, Version=…, Token=…`.
- In URLs, die Kodi öffnet (Stream, Untertitel, Websocket), `ApiKey=`. Kein `api_key`, kein `X-Emby-*`, keine `/emby`-Routen.
- Quick Connect: `POST /QuickConnect/Initiate`.
- `/Items` immer mit `parentId`, `includeItemTypes`, `recursive`.
- Die Fortsetzposition steht nur in den `UserData`.
- Für Musik `/Items?includeItemTypes=MusicArtist`, nicht `/Artists`.

---

## 4. Erwogene Wege

| Weg | Kurz | Vorteil | Nachteil |
|---|---|---|---|
| A. Sauberer Neubau | alles neu | freie Struktur | Musik-DB, Reporting-Randfälle und Kodi-Eigenheiten müssen neu gelernt werden, durch Fehler bei Nutzern |
| **B. Neubau mit gezielter Portierung** | neues Repo, neue Architektur; bewährte Teile werden mit den Fork-Tests als Spezifikation übernommen | freie Struktur, bekannte Regeln | Gefahr, Teile zu übernehmen, ohne sie zu verstehen |
| C. Fork umbauen | jellyfin-kodi schrittweise umbauen | läuft ab Tag 1 | jeder Schritt berührt globalen Zustand; die Architekturziele erreicht man nur halb |

**Entschieden:** Weg B. Portiert werden Regeln, SQL-Texte und Tests, kein Code am Stück. Was übernommen wird, steht in 12.

---

## 5. Entscheidungen des Owners

| Thema | Entscheidung |
|---|---|
| Medien | Filme, Serien, Musik, Musikvideos |
| Bibliotheksmodus | Sync ist der Hauptfall, Durchsuchen die Alternative. Begonnen wird mit Sync. |
| Verbindungen | mehrere; je Verbindung ein Server und ein Benutzer. Zwei Benutzer auf einem Server sind normal. Jede Verbindung kann einen eigenen Namen tragen; ohne Namen zeigt Jellybear „Server (Benutzer)“. |
| Mehrere Quellen | Eine Bibliothek eines Servers ist nur einmal wählbar, als Sync oder als Durchsuchen, über alle Verbindungen zu diesem Server. Bibliotheken verschiedener Server dürfen in dieselbe Kodi-Bibliothek synchronisieren. Doppelte Titel erscheinen in der ersten Version zweimal; zusammenführen kommt später und nur bei Bedarf. |
| Koexistenz | Jellybear berührt nur Zeilen, die es selbst angelegt hat, und führt eine eigene Mapping-Tabelle. Kein Wipe oder Reset der ganzen Kodi-DB. Fremde Zeilen (PKC, jellyfin-kodi während des Umstiegs, lokale Quellen) werden toleriert. Einzige Ausnahme, vom Benutzer ausgelöst und derzeit ruhend (`MOVE_ENABLED = False`, Schritt 4): das Entfernen der Zeilen von jellyfin-kodi, nur über dessen eigenes Mapping in `jellyfin.db` und nur bei passenden IDs. Ebenfalls vom Benutzer ausgelöst: das Entfernen von Zeilen einer früheren Installation (I5). |
| Anmeldung | Quick Connect oder Benutzername/Passwort |
| Zugangsdaten | Der Token wird immer gespeichert. Das Passwort wird pro Verbindung optional gespeichert, Default an, damit Jellybear sich nach einer Sperre oder einem widerrufenen Token selbst neu anmeldet. Es liegt in einer eigenen Datei im Add-on-Profil mit Modus 600, ohne Schein-Verschlüsselung. |
| Zertifikat | Schalter „HTTPS-Zertifikat prüfen“ pro Verbindung |
| Bilder | keine Optionen für Bildqualität |
| Wiedergabe | nur HTTP |
| Durchsuchen | freigegebene Bibliotheken durchgehen und Titel starten, dazu Jellyfin-Playlists. Keine Suche, kein Live-TV, keine Browse-Widgets. |
| Segmente | Pflicht; Skip-Knöpfe über den Segment-Vertrag der Skin. Defaults: Intro Knopf, Rückblick Knopf, Abspann Knopf, Vorschau nichts, Werbung automatisch überspringen. |
| Kapitel | Pflicht |
| Smarter Sync | Volle Syncs und große Änderungen laufen schnell. Kleine Änderungen (neues Item, Metadaten, Gesehen/Fortsetzen von anderen Clients, Löschungen) kommen jederzeit von selbst an, ohne Wiedergabe oder Oberfläche zu stören. |
| Sofort | Was geht, wirkt sofort; ein Resume-Reset ist lokal ohne Verzögerung sichtbar und geht sofort an den Server. |
| Fehler | Ein Fehler an einem Item stoppt nie den ganzen Sync. |
| Optionen | Jede Option ist für normale Nutzer verständlich. Sonderfälle stehen unter Erweitert und werden möglichst erkannt und vorgeschlagen. |
| Weg | B |

---

## 6. Architektur

### 6.1 Schichten

```
Domäne (reines Python, kein xbmc)
  Modelle, Regeln, Zustandsautomaten
        ▲
Anwendung (reines Python, nur gegen Ports)
  ConnectionService, SyncService, EventBuffer, PlaybackService,
  SegmentService, RebuildService, BrowseService (ab Schritt 3)
        ▲
Ports (Protokolle/ABCs)
  MediaServer, ServerEvents, LibraryStore, MappingStore, KodiSignal,
  PlayerPort, SettingsPort, SecretsPort, UiPort, SkinContract, Clock
        ▲
Adapter
  jellyfin/ (HTTP, Websocket, LAN-Suche)   kodi_db/ (Video, Musik, Schema)
  mapping/ (SQLite jellybear.db)           kodi/ (Player, Monitor, JSON-RPC,
  secrets/ (Datei, 600)                           Settings, Dialoge, Plugin-Router)
```

Regeln (Vorschlag):

- Hexagonal nur an Rändern, die wechseln oder in Tests ersetzt werden.
- Keine DI-Frameworks. Die Verdrahtung steht von Hand in `composition.py`.
- Kein Port für etwas mit nur einer Implementierung und ohne Testbedarf.
- Window-Properties sind nur Schnittstelle zur Skin, nie interne Kommunikation.

### 6.2 Modulplan (Vorschlag)

```
plugin.video.jellybear/
  addon.xml                 xbmc.python 3.0.1, service start="login", pluginsource video audio
  default.py                Plugin-Einstieg: nur Router importieren
  service.py                Service-Einstieg: composition.build_service().run()
  resources/settings.xml    Optionen aus 8
  resources/language/       en_gb, de_de
  resources/lib/jellybear/
    domain/
      model.py              Connection, LibraryChoice, ItemRef, MediaItem, UserData, Segment, Chapter
      choice.py             Regel „Bibliothek je Server nur einmal“
      sync_plan.py          Etag-Vergleich, Wasserstände, Batch-Bildung
      events.py             Ereignis-Typen, Zusammenfassen (entfernt > geändert > UserData)
      gate.py               darf jetzt geschrieben/signalisiert werden? (Wiedergabe, Dialog, Leerlauf)
      reporting.py          Zustandsautomat Start/Fortschritt/Pause/Seek/Stopp
      segments.py           Segment-Entscheidung Knopf/Skip/Nichts, Skip-Ziel
      errors.py             ItemError, ConnectionError, AuthError, SchemaUnknown
    ports/                  ein Modul je Port aus 6.3
    app/
      connection_service.py Anmelden, Version prüfen, Token erneuern, LAN-Suche
      sync_service.py       erster Sync, Nachholen, Live-Ereignisse
      event_buffer.py       Entprellen 2–10 s, Zusammenfassen
      playback_service.py   Pfad auflösen, PlaybackInfo, Reporting, Resume
      segment_service.py    Segmente laden, Skin-Vertrag, Auto-Skip
      rebuild_service.py    eigene Zeilen löschen, neu synchronisieren
    adapters/
      jellyfin/  client.py (requests.Session je Verbindung), auth.py, api.py, dto.py,
                 websocket.py, discovery.py (UDP 7359)
      kodi_db/   schema.py (Kodi 21, Kodi-22-Familie; Gate nach Tabellen/Spalten), video_writer.py, music_writer.py (Schritt 2),
                 sql/ (portierte Abfragen), coexist.py (eigene/geteilte Zeilen)
      mapping/   store.py, migrations.py
      kodi/      player.py, monitor.py, jsonrpc.py, signal.py, settings.py, ui.py,
                 skin_contract.py, router.py, ipc.py
      secrets/   file_secrets.py
    composition.py
  tests/
    unit/  adapters/  fixtures/{jellyfin,kodi_db}/  stubs/xbmc*/
```

### 6.3 Ports (Vorschlag, Kern der Signaturen)

| Port | Methoden |
|---|---|
| `MediaServer` | `public_info()`, `authenticate(user, pw)`, `quick_connect()`, `libraries()`, `items(lib, types, since=None, ids=None, page)`, `id_etags(lib, types)`, `count(lib, types)`, `user_data(item)`, `set_user_data(item, …)`, `playback_info(item, profile)`, `segments(item)`, `report_start/progress/stop(…)`, `image_url(item, kind, tag, width)`, `stream_url(…)` |
| `ServerEvents` | `subscribe(callback)`, `connected`, Reconnect selbst |
| `LibraryStore` | `schema()`, `begin()`, `write_movie/show/season/episode(item)`, `write_user_data(ref, ud)`, `remove(ref)`, `owned_rows_check()` |
| `MappingStore` | Verbindungen, Bibliothekswahl, `item_map`, geteilte Zeilen, Wasserstände, Fehlerliste |
| `KodiSignal` | `user_data_changed(refs)`, `batch_written(kind)`, `expect_echo(refs)` |
| `PlayerPort` | Ereignisse rein (Start, AVStarted, Pause, Seek, Stopp, Ende), `time()`, `seek()`, `play_next()` |
| `SettingsPort`, `SecretsPort` | lesen/schreiben, Änderungs-Ereignis |
| `UiPort` | Dialoge (Auswahl, Eingabe, OK, Ja/Nein), Hintergrund-Fortschritt, Hinweis |
| `SkinContract` | `segments_handled()`, `publish_segments(item, segs)`, `clear()` |
| `Clock` | Serverzeit, Monotonzeit, Leerlauf |

### 6.4 Prozesse

- **Service:** läuft dauerhaft. Er hält Verbindungen, Websockets, Event-Puffer, einen Writer je Kodi-DB, den Player-Monitor und den Segment-Timer.
- **Plugin (`default.py`):** dünn. Für die Wiedergabe fragt es den Service über `ipc.py` nach der aufgelösten URL; ohne Service ruft es den Server direkt an.
  - Ziel: unter 500 ms vom OK bis `setResolvedUrl` auf dem AM6B (Vorschlag).
  - Kanal: lokaler TCP-Socket auf 127.0.0.1 oder Home-Property mit Ticket. Das wählt der Builder.
- **Threads:** ein Writer je Kodi-DB (nie zwei Transaktionen gleichzeitig), 2 Fetcher je Verbindung, ein Websocket je Verbindung.
- **Lesezeichen (Ausnahme vom einen Writer, bewusst):** Kodis Benutzer-Lesezeichen (`bookmark.type = 0`) unserer Streams und ihre `path`/`files`-Zeilen schreibt ein eigener Lesezeichen-Thread, nicht der Writer der Video-DB. Diese Zeilen gehören nicht zur Bibliothek: Kodi legt sie unter der aufgelösten Stream-URL an (`http://server/Videos/<id>/stream`), kein Sync, Rebuild oder Entfernen von Jellybear fasst sie an, und der Writer hält keine Zuordnung zu ihnen. Sie müssen aber geschrieben werden, solange Kodi auf `setResolvedUrl` wartet, also vom IPC-Thread aus und nicht hinter einem laufenden Sync in der Schleife. Darum: genau ein Thread (`app/bookmark_service.py`) schreibt sie, jeder Zugriff in einer eigenen kurzen Verbindung (`BEGIN IMMEDIATE`, 2 s Wartezeit) außerhalb der Writer-Transaktionen; Wiedergabe-Aufträge gehen in seiner Warteschlange vor, der IPC-Thread wartet höchstens 2 s und schreibt selbst nichts; ein Auftrag, der erst nach dieser Frist dran ist, schreibt nichts in Kodi (das übernimmt der Abgleich nach dem Stopp). Der Stopp stellt den Auftrag nur ein, der Playback-Worker wartet nie auf Server oder DB. Eigener Zustand in `bookmarks.db`, nicht in `jellybear.db`.

### 6.5 Add-on-Daten (Vorschlag)

`special://profile/addon_data/plugin.video.jellybear/`:

- **`jellybear.db` (SQLite):**
  - `connection(id, server_id, server_url, server_name, user_id, user_name, verify_tls, device_id, name)`; `name` ist der Name, den der Benutzer vergibt, `''` der automatische (Server und Benutzer). Die Spalte kommt additiv dazu, ohne neue Schemanummer: 0.3.1 ignoriert sie nach einem Downgrade.
  - `library_choice(server_id, library_id, connection_id, mode)` mit UNIQUE `(server_id, library_id)`
  - `item_map(connection_id, item_id, library_id, kodi_type, kodi_id, file_id, path_id, etag, played, play_count, position, runtime, kodi_db)`, Schlüssel `(connection_id, item_id)`, Kodi-seitig gesucht über den Index `(kodi_db, kodi_type, kodi_id)`
  - `shared_row(kodi_db, kodi_table, row_id, name)`, Schlüssel `(kodi_db, kodi_table, row_id)`; eine Zeile heißt „von uns angelegt“, solange die Kodi-Zeile noch `name` trägt
  - `kodi_db` ist `video` (seit Schema 3 in beiden Schlüsseln; ältere Zeilen bekommen `video`), mit der Musik kommt `music` dazu. So sind Genre 5 der Video-DB und Genre 5 der Musik-DB zwei Zeilen.
  - `watermark(connection_id, library_id, server_time)`
  - `failed_item(connection_id, jellyfin_id, error, tries, last_try)`
  - `meta(schema_version, art_key)`
- **Anhängen:** jeder Kodi-Store hängt `jellybear.db` an seine eigene Verbindung als `jb` an (`ATTACH`); seine SQL auf `jb.shared_row` und `jb.item_map` nennt immer den eigenen `kodi_db`. Ein Musik-Store öffnet später eine eigene Verbindung zu MyMusic und hängt `jellybear.db` dort genauso an. R9 gilt je Verbindung: `BEGIN IMMEDIATE` auf einer Kodi-Verbindung sperrt auch `jb`, also schreibt der MappingStore nicht, solange irgendeine Store-Transaktion offen ist; eine Video- und eine Musik-Transaktion laufen auf `jb` nacheinander.
- **`bookmarks.db` (SQLite, nur der Lesezeichen-Thread):** `base(connection_id, key, seconds, doc_id)` (Stand beider Seiten nach dem letzten Abgleich, Basis des Dreiwege-Abgleichs, mit der Id des Server-Dokuments, gegen das er abgeglichen wurde), `item(connection_id, item_id, key)` (Ids je Schlüssel, für neu angelegte Items und mehrere Versionen), `thumb(connection_id, key, second, thumb)` (Kodis eigene Vorschaubilder). Die Basen werden erst nach einem bestätigten POST und dem Schreiben in Kodi festgehalten. Löschen wird nie aus Fehlendem geschlossen, nur gesehen: In Kodi löscht der Benutzer ein Lesezeichen nur im Lesezeichen-Dialog und nur für die laufende Datei (`CGUIDialogVideoBookmarks::Delete`/`ClearBookmarks` auf `CurrentFileItem().GetDynPath()`); also zählt hier nur, was zu Beginn einer Wiedergabe von uns in der laufenden Datei stand und beim Stopp in derselben `files`-Zeile (`idFile`) fehlt. Der Abgleich nach dem Stopp steht in der Warteschlange vor späteren Wiedergaben; eine Wiedergabe desselben Titels, die vor dem Stopp-Ereignis aufgelöst wird, nimmt dessen Löschungen mit. Alles andere, was Kodi hält (zurückgesetzte oder neue Datenbank, verpasster Stopp), fügt nur hinzu. Auf dem Server trägt jedes Dokument unter `meta/jellybear/v1` seine Id; ein fehlender Schlüssel zählt nur als gelöscht, wenn die Basis dieses Schlüssels gegen genau dieses Dokument abgeglichen wurde (gleiche Id in `base.doc_id`). Gegen ein Dokument mit anderer oder ohne Id (neu, zurückgesetzt, aus einer Sicherung, ältere Beta) fügt jeder Schlüssel bei seinem ersten Abgleich nur hinzu; danach trägt seine Basis die Id (ein Dokument ohne bekommt eine).
- **`secrets.json`:** pro Verbindung Token und optional Passwort, `os.chmod(0o600)` nach jedem Schreiben. Jedes Ändern (lesen, ändern, schreiben) hält die Sperrdatei `secrets.json.lock` (`O_CREAT|O_EXCL`, nach 10 s veraltet, bis zu 5 s gewartet). Reste (`.secrets-*.tmp`, `secrets.json.bad`) räumen Dienststart und `forget` weg.
- Kodi-Settings nur für die Optionen in 8, kein Zustand.

### 6.6 Ohne Kodi testbar

- die ganze Domäne;
- alle Anwendungsdienste mit Fake-Ports;
- der Jellyfin-Adapter gegen aufgezeichnete Antworten eines 12.x-Servers;
- der Kodi-DB-Adapter gegen echte DB-Dateien aus Kodi 21 und 22;
- der Mapping-Store;
- die Secrets-Datei samt Modus.

Nur in Kodi (kodi-dev) testbar: Player-Callbacks, Dialoge, Widget-Signal, echte Wiedergabe, Skin-Vertrag mit Nightcity.

---

## 7. Fachliche Regeln

### 7.1 Kodi-DB schreiben

- Direkt per SQL, mit der aus jellyfin-kodi portierten SQL für MyVideos131 und MyMusic83.
- Zwei Schema-Adapter (Vorschlag): Kodi 21 (131/83) und die Kodi-22-Familie (Video 143 bis 151, Musik ab 84; bekannt sind 143, 150, 151 bzw. 84, 85; ein späteres Kodi oder eine höhere Video-Version wird abgelehnt, bis ein Release die Grenze hebt). Unterschiede: `videoversion.itemType` (Kodi 21: 0/1; ab v134: 1/2) und neue Spalten mit Defaults.
- Explizite Spaltenlisten in jedem `INSERT`.
- **Schema-Gate** (Vorschlag): Beim Start prüft Jellybear per `PRAGMA table_info` die Tabellen und Spalten, die der gewählte Adapter braucht, nicht die genaue Versionsnummer. Es schreibt nur, wenn alle passen. So laufen 150, 151 und ein finales 22.0 mit anderer Nummer, solange sie kompatibel sind. Sonst schreibt Jellybear nicht, pausiert den Sync und meldet „Diese Kodi-Version kennt Jellybear noch nicht“. Es löscht und migriert nichts.
- DB-Datei über `special://database/` und die erkannte Kodi-Version finden.
- IDs per `INSERT` ohne ID und `cursor.lastrowid`. Kein `max(id)+1`, kein `INSERT OR REPLACE` auf geteilten Tabellen.
- Schreiben in `BEGIN IMMEDIATE`, eine Transaktion je Batch oder Seite (ca. 100 Items), Retry bei `SQLITE_BUSY`; bleibt die Datenbank gesperrt (Kodis Clean, sein `VACUUM`, ein anderes Add-on), bricht die Arbeit ohne Meldung ab und läuft nach einer Pause von 10 s erneut (in der Pause wartet keine weitere Arbeit auf die Sperre), ohne Ausfallzustand. Das Journal schaltet Jellybear nicht um.
- Plugin-Pfad in der Kodi-DB: `plugin://plugin.video.jellybear/play/{connection_id}/{kind}/{item_id}` mit `kind` = Kodi-Typ (`movie`, `episode`, `musicvideo`), nur IDs, keine Sonderzeichen. Songs behalten `play/{connection_id}/{item_id}`, die Musik-DB sucht keinen Scraper. Die alte Form `play/{connection_id}/{item_id}` wird weiter abgespielt (Favoriten).
- Pfadzeilen: je Typ eine Zeile für `play/{connection_id}/{kind}/` mit `strContent` `movies`, `tvshows` (Episoden, `useFolderNames=1`) bzw. `musicvideos`, `strScraper` `metadata.local`, `noUpdate=1`. Grund: Kodi sucht den Scraper über die Verzeichnis-Zeichenkette der Datei (`GetScraperForPath`); `GetParentPath` einer Plugin-URL springt zur Wurzel, ohne Typordner fände es keine Pfadzeile und der Info-Dialog bliebe leer. Ein Typordner je Typ, weil ein Verzeichnis nur einen Inhaltstyp trägt: mit `tvshows` würde eine Film-dbid über `GetEpisodeInfo` die falsche Zeile öffnen. Nach Kodis „Bibliothek bereinigen“ schreibt Jellybear die Pfadzeilen zurück.
- Serien: Serienzeilen und Tops liegen unter `show/<connection_id>/…`, beide mit `strContent` `tvshows` und `metadata.local`, die Serienzeilen zusätzlich mit `useFolderNames=1`; `addon.xml` deklariert `<medialibraryscanpath content="tvshows">show/`. Grund: Ein nacktes Item braucht einen Scraper an der Serienzeile, sonst bleibt der Info-Dialog leer.
- `check_exists` (Kodis `CheckExists` auf Plugin-Pfade) antwortet für gemappte Serien und die Bibliotheken einer lebenden Verbindung mit ja, und mit ja, wenn `jellybear.db` nicht lesbar ist. Grund: Kodi 21 löscht bei einer teilweisen Bereinigung die Inhaltszeilen von Plugin-Pfaden, sofern `CheckExists` nicht antwortet.
- 0.3.0-Zeilen zieht Jellybear bei jedem Start an Ort und Stelle auf die neue Form um (Dateiname, Episoden-`c18`, Serienzeilen und Tops, dazu die Typordner-Zeilen). IDs, Resume-Punkte und Gesehen-Status bleiben, kein Titel entsteht doppelt. Zurück auf 0.3.0 ist nicht unterstützt.

### 7.2 Koexistenz (entschieden; Ausführung Vorschlag)

1. Jellybear ändert und löscht nur Zeilen aus `item_map`: die Medienzeilen, deren `files`, `path`, `bookmark`, `streamdetails`, `uniqueid`, `rating`, `art`, `videoversion` und die Links dieser Medien.
2. Pfade nur unter `plugin://plugin.video.jellybear/`. Keine fremde Pfadzeile wird wiederverwendet.
3. Geteilte Nachschlagezeilen (`actor`, `genre`, `studio`, `country`, `tag`, `sets`, Musik `artist`, `genre`) werden per Name wiederverwendet. Gelöscht wird nur, was `created_by_us` ist und auf das kein Link mehr zeigt, von wem auch immer. Fremde Zeilen werden nie umbenannt; ihre Bilder und Biografien werden nie überschrieben.
4. Keine globalen Eingriffe:
   - kein `DELETE` ohne eigene IDs;
   - keine „für alle“-Migrationen;
   - kein `VACUUM`;
   - kein Leeren der Texture-DB;
   - kein `UpdateLibrary` ohne Pfad.
5. „Bibliothek neu aufbauen“ löscht nur eigene Zeilen über das Mapping, je Verbindung oder Bibliothek.
6. Kodi-Ereignisse und Wiedergabe für fremde Zeilen werden ignoriert.
7. Ist `plugin.video.plexkodiconnect` oder `plugin.video.jellyfin` installiert, kommt bei der Einrichtung einmal ein Hinweis: deren Reset löscht auch Jellybear-Titel, und Jellybear holt sie selbst zurück.
8. Die Drift-Prüfung beim Start betrachtet nur eigene Zeilen und repariert still.

Die Liste der heutigen Verstöße in jellyfin-kodi und PKC steht in evaluation.md 3.12.

### 7.3 Mehrere Quellen (entschieden)

- `library_choice` ist UNIQUE auf `(server_id, library_id)`.
- Im Bibliotheks-Dialog einer zweiten Verbindung zum selben Server ist eine gewählte Bibliothek ausgegraut: „Schon über ‹Verbindung› gewählt“.
- Marker im Bibliotheks-Dialog: Kodis „ausgewählt“-Markierung steht an jeder Bibliothek, die an ist (Synchronisieren oder Durchsuchen). Aus-Zeilen, „Fertig“, ausgegraute und nicht unterstützte Zeilen bleiben ohne Markierung. Keine festen Farben, kein Fett. Der Fokus bleibt auf der zuletzt angeklickten Zeile, ohne sie zu markieren; beim ersten Öffnen steht er auf „Fertig“. Grund: `preselect` von `Dialog.select` markiert die Zeile und Kodi fokussiert die erste markierte, ein Fokus ohne Markierung ist nur von außen möglich. Darum wartet ein Thread auf `Window.IsActive(selectdialog)` und setzt `SetFocus(3,<Zeile>,absolute)` (`KodiUi.select(..., marked=…)`). Läuft der Dialog nicht binnen etwa 2 s auf, gibt der Thread auf. Der Thread feuert erst, wenn der Dialog der oberste modale Dialog ist (`Window.IsModalDialogTopmost`; `IsTopmost` zählt auch Toasts mit, und `SetFocus` geht an den obersten modalen Dialog). Folge des Aufgebens: Fokus auf der ersten markierten Zeile; dasselbe gilt für eine Skin ohne Liste 3. Nightcity liest die Markierung als „aktueller Wert“, Estuary färbt den Text.
- Gleiche Titel verschiedener Server sind getrennte Zeilen mit getrenntem Gesehen-Status.
- Kodi-Sets werden über den Namen geteilt; es gilt Regel 3 aus 7.2.
- Zusammenführen als Kodi-Videoversionen kommt später, nur bei Bedarf.

### 7.4 Smarter Sync (entschieden als Anforderung; Design Vorschlag)

**Quellen:**

- Websocket `LibraryChanged` (nur IDs) und `UserDataChanged` (vollständige UserData, ohne Nachladen anwendbar);
- `/Items?minDateLastSaved=` und `minDateLastSavedForUser=`;
- Zählabgleich (`limit=0`, `enableTotalRecordCount=true`);
- ID/Etag-Liste.

Kein Sync-Queue-Plugin.

**Nachholen:**

- Auslöser: Start, Websocket-Reconnect, `System.OnWake`; alle 15 min nur im Leerlauf; alle 2 min, solange der Websocket fehlt.
- Wasserstand je (Verbindung, Bibliothek) auf Serverzeit (HTTP-Header `Date`), minus 5 min Sicherheitsabstand.
- Der Wasserstand rückt nur vor, wenn alles durchlief. Item-Fehler halten ihn nicht auf.

**Websocket:**

- `wss://…/socket?ApiKey=…&deviceId=…`.
- `KeepAlive` im Takt von `ForceKeepAlive`/2.
- Ping alle 30 s, aber ohne `ping_timeout` von websocket-client: Kestrel schickt alle 2 min ein unverlangtes Pong, das die Bibliothek als verspätete Antwort liest und die Verbindung abbricht. Stattdessen schließt der KeepAlive-Takt die Verbindung, wenn länger als 2 × Takt + 10 s nichts ankam; dann greift der Backoff.
- Backoff 1, 2, 5, 10, 30, dann alle 60 s.
- Nach dem Reconnect `POST /Sessions/Capabilities/Full`.

**Puffer:**

- Schlüssel (Item, Art); „entfernt“ schlägt „geändert“, „geändert“ schlägt „UserData“.
- Schreiben nach 2 s Ruhe, spätestens nach 10 s.
- Laden per `/Items?ids=` mit bis zu 100 IDs; fehlende Eltern im selben Batch.
- Über 200 IDs: Seitenmodus wie beim vollen Sync.

**Gate während Video:**

- UserData fremder Items sofort schreiben, ohne Signal.
- UserData des laufenden Items von anderen Clients ignorieren.
- Metadaten, neue Items und Löschungen erst 5 s nach dem Stopp.
- Große Stöße und der erste Sync pausieren.
- Keine Dialoge und kein `Container.Refresh`.

**Leerlauf** (kein Player und `System.IdleTime(120)` oder Bildschirmschoner):

- Fehlerliste erneut versuchen;
- Zählabgleich;
- täglich reihum eine ID/Etag-Runde;
- Bild-URLs umschreiben;
- aufräumen.

Nach jedem Batch abbrechbar.

**Kodi Bescheid geben** (ohne Quellenscan):

- Einzelne UserData per JSON-RPC `VideoLibrary.Set*Details`. Kodi meldet `OnUpdate`, wenn sich `playcount` oder `lastplayed` ändert.
- Nach SQL-Batches ein `VideoLibrary.Scan` auf einen nicht vorhandenen Pfad im Add-on-Profil, `showdialogs: false`. Kodi meldet dann `OnScanFinished`, ohne Quellen zu scannen. Das ist Kodi-21-Code (evaluation.md 4.6); Kodi 22 und Musik muss der Builder in kodi-dev bestätigen.
- Ausnahme Kodi 21 mit `<videolibrary><cleanonupdate>true` in `special://userdata/advancedsettings.xml`: Kodi 21 bereinigt nach dem Scan eines nicht vorhandenen Pfads die ganze Bibliothek (Kodi 22 überspringt das). Dort kein Scan; stattdessen `Container.Refresh` für die offene Liste (nicht in einem Jellybear-Ordner: dort bleibt er offen, bis der Nutzer ihn verlässt, weil der Refresh das Plugin neu aufruft), Widgets aktualisieren sich später. Zusätzlich geht dort ein `AudioLibrary.Scan` auf den nicht vorhandenen Pfad hinaus (je Batch einer; mit Musik-Signal derselbe wie für Musik): Kodi 21 merkt sich `Library.HasContent`, und nur ein Scan setzt es zurück; ein Musik-Scan eines fehlenden Pfads bereinigt nichts. Das Log sagt es einmal. Die Datei wird einmal je Service-Start gelesen; fehlt sie oder ist sie kaputt, gilt „aus“.
- Eigene Echos (`VideoLibrary.OnUpdate` auf selbst gesetzte IDs) werden verworfen.

**Kodis Bibliothek bereinigen** („Bibliothek bereinigen“, `cleanonupdate`):

- Jeder Film trägt als Elternpfad (`movie.c23`) den Pfad seiner Datei. Ohne ihn löscht Kodis Bereinigung Plugin-Filme sofort; mit ihm behält eine stille Bereinigung sie, eine manuelle fragt. Filme ohne `c23` aus älteren Versionen bekommen ihn einmal je Service-Start in der Drift-Reparatur.
- Auf `VideoLibrary.OnCleanFinished` läuft die Drift-Reparatur für jede aktive Verbindung, sobald das Gate Schreiben erlaubt, auch nach mehreren Meldungen nur einmal. Sie schreibt entfernte Filme und Episoden zurück, ebenso die Pfadzeilen, die eine Bereinigung genommen hat.

**Anzeige:**

- Hintergrund-Balken nur beim ersten Sync und bei Stößen über 200 Items, nie während Video.
- „Server nicht erreichbar“ einmal je Ausfall.
- Fehler einzelner Items erst ins Log, ab Schritt 2 als Zeile im Add-on-Menü.
- Nie ein modaler Dialog aus dem Service, außer bei der Einrichtung.

### 7.5 Erster Sync und Fehler pro Item

**Erster Sync** (Vorschlag):

- Seiten zu 100–200 Items mit genau den nötigen `fields`.
- Neueste zuerst (`sortBy=DateCreated`).
- 2–3 parallele Abrufe, ein Writer.
- Fortsetzbar ab der letzten fertigen Seite.
- Episoden pro Serie über `/Shows/{id}/Episodes`.

**Musik** (ab 0.3.2):

- Erst die Künstler, dann die Songs. Jede Song-Seite holt ihre noch fehlenden Alben per ID und schreibt sie in derselben Transaktion vor ihre Songs, wie Serien und Staffeln mit ihren Episoden. Eine eigene Alben-Phase gibt es nicht mehr. Der Fortschritt zählt nur die Songs.
- Grund: Kodis Album-Info wartet endlos, wenn `CMusicDatabase::GetAlbum` scheitert. Das passiert bei einem Album ohne Song oder ohne Album-Künstler. Darum wird kein Album ohne Song festgeschrieben oder per Scan-Signal gemeldet, auch nicht bei einem abgebrochenen ersten Sync.
- Endet eine Transaktion mit einem Album ohne Song, nimmt sie es vor dem Commit wieder heraus. Das passiert, wenn seine Songs erst später kommen, alle scheitern, oder das Album allein über den Websocket oder ein Nachholen kommt. Ebenso geht ein schon geschriebenes Album, dessen letzter Song zu einem anderen Album wechselt oder entfernt wird. Seine ID steht dann im Meta-Schlüssel `empty_albums:<Verbindung>:<Bibliothek>`. Der Zählabgleich zählt es als vorhanden und holt es nicht bei jedem Lauf neu. Sein erster Song bringt es mit. Fehlt es auf dem Server, fällt es beim nächsten Abgleich mit ID-Liste aus dem Schlüssel.
- Drift-Reparatur: unsere Alben ohne `album_artist`-Zeile oder ohne Song und unsere Songs ohne `song_artist`-Zeile gelten als abgedriftet (eine Abfrage je Typ). Jellybear holt sie neu und schreibt sie in dieselben Zeilen. So ein Zustand entsteht, wenn ein anderes Add-on eine Künstlerzeile löscht, die wir per Name mitbenutzen (Kodis Trigger nimmt unsere Links mit), oder bei einem Album, das 0.3.1 vor seinen Songs schrieb. Ein Album, das danach noch keinen Song hat, geht. Fehlt Kodis Zeile `[Missing Tag]`, bleiben Alben und Songs ohne Künstler außen vor: ein neues Schreiben gäbe ihnen keinen Link.
- Künstler bleiben, wie sie sind: ein Künstler ohne Album oder Song öffnet sich in Kodi trotzdem.

**Fehler pro Item** (entschieden):

- Jedes Item läuft in einem `SAVEPOINT`. Bei Fehler `ROLLBACK TO`, Eintrag in `failed_item`, weiter.
- Fehlgeschlagene Items werden beim nächsten Lauf und im Leerlauf erneut versucht.
- Netz- und Auth-Fehler sind keine Item-Fehler; sie pausieren die Verbindung.

### 7.6 Wiedergabe

**Ablauf:**

- Plugin-Pfad → `POST /Items/{id}/PlaybackInfo` mit dem Geräteprofil „Kodi spielt fast alles“ (Vorschlag).
- `SupportsDirectStream` → `/Videos/{id}/stream?static=true&mediaSourceId=…&ApiKey=…`.
- Sonst die `TranscodingUrl` des Servers, unverändert.
- Externe Untertitel immer per `ListItem.setSubtitles`.

**Reporting:**

- `/Sessions/Playing` beim Start;
- `/Progress` alle 10 s und bei Pause, Seek, Spurwechsel (Vorschlag);
- `/Stopped` beim Stopp, auf die Sekunde, nie negativ.
- Ein abgewiesener Report wird nicht wiederholt.
- Fremde Wiedergabe sofort ignorieren.
- Bricht die Wiedergabe beim Warten ab, wird abgebrochen.
- Spezifikation sind die Fork-Tests (12).

**Gesehen:**

- Der Server entscheidet.
- Nach dem Stopp liest Jellybear die UserData und schreibt sie per JSON-RPC in Kodi (Vorschlag).

**Resume-Reset** (entschieden sofort):

- Kodi → Server: `VideoLibrary.OnUpdate` mit Resume 0 → `POST /UserItems/{id}/UserData` mit `PlaybackPositionTicks=0`. Fallback `DELETE /UserPlayedItems/{id}` bei Ablehnung.
- Durchsuchen: Für einen Titel ohne Bibliothekszeile meldet Kodi (21 und 22) beim eigenen „Gesehen/Ungesehen“ nichts und beim „Position zurücksetzen“ höchstens die Id -1 ohne Pfad; ohne `files`-Zeile (auf einem anderen Gerät gespielt) auch das nicht. Deshalb stehen „Als gesehen/ungesehen markieren“ und „Position zurücksetzen“ im eigenen Menü „Jellybear …“ der Zeile, mit denselben Aufrufen und demselben Fallback, danach Browse-Cache verwerfen und Ordner neu laden. Der Eintrag erkennt eine Browse-Zeile an ihrer URL (Verbindung und Server-Id) und dem Medientyp, einen Bibliothekstitel an der DBID. Aus fehlenden Kodi-Zeilen wird nie auf den Serverstand geschlossen.
- Staffel-Resets nach Kodis Transaktion.
- Server → Kodi über `UserDataChanged`.
- Lokal ist der Reset schon sichtbar, weil Kodi ihn selbst geschrieben hat.

**Segmente** (entschieden):

- `GET /MediaSegments/{id}` beim Start.
- Skin-Vertrag aus `segments.md`: nur die Typen auf „Knopf zeigen“ setzen, dann `NotifyAll(plugin.video.jellybear, segments)`.
- Auto-Skip über einen Positions-Timer im Service.
- Ein Skip ans Dateiende startet das nächste Item.
- Fremde Wiedergabe: `segments.*` nicht anfassen.

**Kapitel** (entschieden Pflicht):

- v0.1 verlässt sich auf die Container-Kapitel, die Kodi über HTTP liest.
- Bei Transkodierung gehen sie verloren; das ist bekannt.
- Schritt 3 (Vorschlag): Der Skin-Vertrag bekommt `chapters.*` (Start, Name, Server-Bild). Nightcity nimmt die Bilder dann von dort, statt die Stream-URL zu parsen (`scripts/nightcity.py:1642-1702`).

### 7.7 Artwork (entschieden: keine Optionen; Ausführung Vorschlag)

- URL: `/Items/{id}/Images/{Type}/{Index}?tag={ImageTag}&maxWidth={w}`.
- Die Breite je Art folgt automatisch der GUI-Höhe (Werte aus jellyfin-kodi `helper/api.py`, `ART_AUTO_1080`).
- Ändert sich die GUI-Auflösung, schreibt Jellybear die URLs im Leerlauf um.
- Kein Vorab-Cachen.

### 7.8 Verbindung und Zugangsdaten

- **Einrichtung:** LAN-Suche (UDP 7359, Jellyfins eigenes Protokoll) oder Adresse. Das Feld startet leer; Jellybear liest dafür keine Daten eines anderen Add-ons. Eine Adresse ohne Schema versucht zuerst `https://`, `http://` nur, wenn HTTPS keine Verbindung bekommt (nicht bei einem Zertifikatsfehler).
- **Version:** `GET /System/Info/Public`. Bei `ProductName` ≠ „Jellyfin Server“ oder Version < 12 OK-Dialog statt Login (entschieden: klare Meldung; Text Vorschlag):
  > **Jellyfin 12 nötig** – ‹Server› läuft mit Jellyfin ‹Version›. Jellybear braucht Jellyfin 12 oder neuer. Bitte aktualisiere den Server und verbinde dich dann erneut.
- **LAN-Suche:** zu alte Server stehen ausgegraut in der Liste.
- **Anmeldung** (entschieden):
  - Quick Connect, wenn `GET /QuickConnect/Enabled` wahr ist;
  - sonst Benutzername/Passwort;
  - öffentliche Benutzer zum Antippen.
- **Zertifikat:** Schalter pro Verbindung (entschieden). Bei `CERTIFICATE_VERIFY_FAILED` schlägt Jellybear vor, nicht zu prüfen, nur für diese Verbindung (Vorschlag).
- **Neu anmelden:**
  - Nach einem abgelehnten Token einmal mit dem gemerkten Passwort. Lehnt der Server es ab (401), wird es gelöscht, Jellybear meldet „bitte neu anmelden“ und wartet auf „Neu anmelden“ im Verbindungsmenü. Grund: Jellyfin sperrt ein Konto nach einigen Fehlversuchen (keine Zeitsperre).
  - Backoff 1, 5, 15, 60 min nur bei Antworten, die nichts über das Passwort sagen: nicht erreichbar, Timeout, 5xx, jeder andere Status als 401 beim Anmelden.
  - Ohne Passwort (Quick Connect): Meldung „‹Verbindung›: bitte neu anmelden“.
- **Logs:** Token und Passwort sind immer maskiert.
- **Entfernen einer Verbindung:** Secrets, Mapping-Zeilen und eigene Kodi-Zeilen löschen; `POST /Sessions/Logout` versuchen.

---

## 8. Optionen

Verbindungen und Bibliotheken liegen in einem Dialog des Add-ons, nicht in `settings.xml`. Kodi-Settings können keine Listen. Labels und IDs sind Vorschlag, die Inhalte entschieden, wo vermerkt.

**Verbindung** (`settings.xml`, erster Eintrag, Stufe Standard; entschieden vom Owner)

| ID | Label | Default |
|---|---|---|
| `connection.setup` | Verbindungen verwalten … | Aktion, öffnet den Dialog „Verbindungen verwalten“ |

Die Einrichtung ist das Erste, was jeder Nutzer tut. Sie steht deshalb ganz oben in den Einstellungen, nicht unter Erweitert. Wird das Add-on ohne Verbindung geöffnet, startet die Einrichtung von selbst.

**Verbindungen verwalten** (Dialog)

| Element | Label | Default |
|---|---|---|
| Aktion | Verbindung hinzufügen | – |
| Schritt | Server: ‹gefundene Server› / Adresse eingeben | gefundener Server, wenn genau einer |
| Schritt | Anmelden mit: Quick Connect / Benutzername und Passwort | Quick Connect, wenn verfügbar |
| je Verbindung | Passwort merken | **an** (entschieden) |
| je Verbindung | HTTPS-Zertifikat prüfen | **an** (entschieden: Schalter); nur bei `https://` |
| je Verbindung | Bibliotheken … | – |
| je Verbindung | Verbindung entfernen | – |

Hilfe „Passwort merken“: *Meldet Jellybear wieder an, wenn der Server die Anmeldung beendet hat. Das Passwort liegt unverschlüsselt in den Add-on-Daten.*

**Bibliotheken** (Dialog je Verbindung)

| Element | Label | Default |
|---|---|---|
| je Bibliothek | ‹Name›: Synchronisieren / Durchsuchen / Aus | Synchronisieren für Filme und Serien (v0.1), ab Schritt 2 auch Musik und Musikvideos. Aus für andere Typen. Bei einer weiteren Verbindung zum selben Server: Aus. |
| gesperrt | „Schon über ‹Verbindung› gewählt“ | ausgegraut (entschieden) |

In v0.1 gibt es nur Synchronisieren und Aus.

**Wiedergabe → Überspringen** (`settings.xml`, entschieden)

| ID | Label | Default |
|---|---|---|
| `segments.intro` | Intro | Knopf zeigen |
| `segments.recap` | Rückblick | Knopf zeigen |
| `segments.outro` | Abspann | Knopf zeigen |
| `segments.preview` | Vorschau | Nichts |
| `segments.commercial` | Werbung | Automatisch überspringen |

Werte: *Knopf zeigen / Automatisch überspringen / Nichts*. Ohne Segment-Skin wirkt „Knopf zeigen“ in v0.1 wie „Nichts“. Ein eigener Skip-Dialog kommt später.

**Erweitert** (`settings.xml`, Stufe Experte)

| ID | Label | Default | ab |
|---|---|---|---|
| `library.rebuild` | Bibliothek neu aufbauen … | Aktion, nur eigene Zeilen | v0.1 |
| `playback.maxbitrate` | Höchste Bitrate | Unbegrenzt | Schritt 3 |

**Automatisch statt Option** (Vorschlag, außer wo vermerkt):

| Fall | Erkennung | Verhalten |
|---|---|---|
| Server < 12 | `/System/Info/Public` | Meldung, kein Login (entschieden) |
| Zertifikat ungültig | SSL-Fehler beim Anmelden | einmal vorschlagen, nicht zu prüfen |
| Transkodierung | PlaybackInfo | Server entscheidet; Hinweis im Log |
| Bitrate unterwegs | Adresse außerhalb privater Netze plus `RemoteClientBitrateLimit` | automatisch begrenzen |
| Segment-Skin | `segments.skin == xbmc.getSkinDir()` | kein eigener Dialog |
| Token widerrufen | 401 | neu anmelden mit Backoff |
| Debug-Log | Kodis Debug-Logging | folgt Kodi |
| Gerätename | `System.FriendlyName` | – |

---

## 9. Umfang v0.1 und Schritte

### v0.1 – Filme und Serien, ein Server (Vorschlag für den Zuschnitt)

- Eine Verbindung in der Oberfläche; Datenmodell, Pfade und Mapping schon mit Verbindungs-ID.
- LAN-Suche, Versionsprüfung, Quick Connect oder Benutzer/Passwort, Passwort merken, Zertifikat-Schalter.
- Filme, Serien, Staffeln, Episoden, Sets; Personen, Genres, Studios, Trailer-Feld; Artwork mit Tag und automatischer Breite.
- Smarter Sync aus 7.4 ohne Fehler-Menüzeile, Skin-Properties und tägliche Etag-Runde.
- Fehler pro Item isoliert.
- Wiedergabe: Direct Stream oder Server-Transkodierung, externe Untertitel, Reporting.
- Gesehen und Fortsetzen in beide Richtungen sofort; Resume-Reset.
- Segmente über den Skin-Vertrag und Auto-Skip; Kapitel aus dem Container.
- Koexistenz-Regeln aus 7.2 vollständig.
- Optionen: „Verbindungen verwalten …“ als erster Eintrag, Überspringen, „Bibliothek neu aufbauen“. Ohne Verbindung startet die Einrichtung beim Öffnen des Add-ons von selbst.
- Kodi 21 auf der Box, Kodi 22 in kodi-dev.

Nicht drin: Musik, Musikvideos, Durchsuchen, Playlists, mehrere Verbindungen in der Oberfläche, Kontextmenü-Aktionen, Cinema-Modus, Fernsteuerung, eigener Skip-Dialog.

Größe: grob 3 000–4 000 Zeilen plus Tests.

### Schritt 2 – Musik, Musikvideos, mehrere Verbindungen

- Musik-Writer (Kodi 21 MyMusic83, Kodi-22-Familie ab 84) mit den Regeln aus jellyfin-kodi. Künstler nach Koexistenz-Regel 3.
- Musikvideos.
- Dialog „Verbindungen verwalten“ mit mehreren Verbindungen und der Regel aus 7.3.
- Kontextmenü: Favorit, Metadaten aktualisieren (Vorschlag).
- Fehlerzeile im Add-on-Menü.

### Schritt 3 – Durchsuchen und Playlists

- Modus Durchsuchen: Bibliotheken als Ordnerbaum, Titel starten. Listen mit Bibliotheks-Properties wie im JellyCon-Fork (`53425ef`).
- Jellyfin-Playlists (Video, Musik) durchsuchen und abspielen. Alles abspielen übernimmt Kodis Kontextmenü („Ab hier abspielen“).
- Browse-Cache im Service-Speicher, per Websocket invalidiert.
- Höchste Bitrate; Kapitel im Skin-Vertrag.

### Schritt 4 – Umstieg von jellyfin-kodi

- Die Prüfung im Setup: erst ein Willkommen, dann die Prüfung. Hat Jellyfin für Kodi noch Titel in der Bibliothek, öffnet Jellybear dessen „Bibliotheken entfernen“; Jellyfin für Kodi entfernt seine Titel selbst; danach deaktiviert der Benutzer es, oder Jellybear bietet das an, sobald es leer ist. Jellybear schreibt nie in dessen Daten.
- Jellybears eigene Entfernung über das `jellyfin.db`-Mapping ist ruhend (`MOVE_ENABLED = False`). Grund: das DB-Format von jellyfin-kodi ändert sich über die Jahre.
- Danach die Forks einstellen.
- Später, bei Bedarf: Cinema-Modus, Fernsteuerung, Extras/Versionen, Zusammenführen von Duplikaten, eigener Skip-Dialog für fremde Skins, Up Next.

#### Vorbedingungen, um das Entfernen wieder einzuschalten

Das Entfernen ist seit 2026-12-01 (Entscheidung des Besitzers) hinter `MOVE_ENABLED = False` abgeschaltet. Diese Punkte aus dem Fable-Review v0.3, 2026-12-01, werden behoben, bevor es wieder eingeschaltet wird.

- I1: Ein aktives Jellyfin für Kodi schreibt nach dem Entfernen auf Kodi-IDs, die inzwischen fremden Zeilen gehören. Das Entfernen läuft nur, solange `plugin.video.jellyfin` deaktiviert oder entfernt ist. Angebot und Root-Eintrag sagen „erst Jellyfin für Kodi deaktivieren“ und kommen zurück, sobald es aus ist. Der Service lehnt einen Lauf ab, solange `enabled()` wahr ist (kehrt R-M10 um). README und Ergebnistext sagen, dass das Add-on aus bleiben muss und vor dem erneuten Aktivieren einen eigenen Reset braucht. Der Owner-Test für das Entfernen (bis 0.3.0 README, Schritte 41–47, mit dem Abschalten entfernt) kommt beim Wiedereinschalten in der Reihenfolge zurück: erst Jellyfin für Kodi deaktivieren, dann entfernen.
- I2: Im Direktpfad-Modus sind zwei passende IDs der ganze Beweis; ein veraltetes Mapping löscht lokale Zeilen. Bis ein stärkerer Beweis existiert, bleiben Direktpfad-Zeilen stehen, und der Nutzer wird darüber informiert. Als Beweis kommt in Frage: der Server-`Path` je gemapptem Item, oder die Ablehnung eines veraltet wirkenden Mappings, mindestens aber die gemappte Pfad-ID plus `strScraper = 'metadata.local'` und `noUpdate = 1` (schützt lokale Zeilen, nicht die Direktpfade von PlexKodiConnect).
- M1: Ein modaler Ergebnisdialog blockiert den Worker, und der Nutzer erfährt zu spät, dass Jellyfin für Kodi erst aus sein muss. Das Ergebnis kommt als Benachrichtigung. Der Rat, das Add-on zu deaktivieren, steht als Root-Zeile, solange es aktiv ist. Getrennt davon sagt der Hinweis beim Start, dass das Entfernen auf einen laufenden ersten Sync folgt.
- M4: Der Fingerprint hasht `jellyfin.db` bei jeder Prüfung, und eine unlesbare Datei hält den Root-Eintrag für immer. Größe und mtime von `jellyfin.db` und `-wal` werden neben dem Fingerprint gemerkt, gehasht wird nur nach einer Änderung. Eine unlesbare Datei darf den Root-Eintrag nicht dauerhaft halten.
- M7: Bleibt bei einem Chunk mit Video- und Musikzeilen die Musik-DB gesperrt, geht der abgeschlossene Video-Teil unter. Der Chunk muss ihn zählen und melden. Das README nennt die Reste von jellyfin-kodi unter `userdata/library` und `userdata/playlists` (Nodes und Playlists).
- M10: Das Angebot wird nicht verlässlich als gemacht markiert, und es bleibt unklar, ob es schon kam. Es wird nach der Antwort über den Service markiert (eine IPC-Operation). Kann der Zustand nicht gelesen werden, wird der Eintrag gelistet.
- I3 × Entfernen: `move=` wird beim Bau des Service entschieden. Öffnet sich Kodis DB erst spät (Opener), bleibt `move` None, der Plugin-Teil bietet das Entfernen nach dem Öffnen aber an, und der Service antwortet „sync off“. Den `MoveService` in `open_dbs` bauen, über `KodiDbs` mitgeben und in `_open_late` setzen, mit einem Test für den späten Fall.
- Bei eingeschaltetem Flag prüfen, dass kein Pfad den Code ungefragt erreicht: IPC-Operation `move_jellyfin_kodi`, Root-Eintrag, `pending()` auf dem Root und der Schlüssel `jellyfin_kodi.move` beim Service-Start. Ein `due`, das ein früherer Build in `jellybear.db` hinterlassen hat, würde das Entfernen sonst beim Start auslösen.

---

## 10. Teststrategie

| Ebene | Was | Wie |
|---|---|---|
| Domäne, Anwendung | Regeln, Puffer, Gate, Wasserstände, Reporting, Segmente, Bibliothekswahl | `pytest`, Fake-Ports, kein `xbmc` |
| Jellyfin-Adapter | DTOs, Paging, Auth-Header, Quick Connect, Version < 12 | aufgezeichnete JSON-Antworten eines 12.x-Servers in `tests/fixtures/jellyfin/` |
| Kodi-DB-Adapter | Schreiben, Ändern, Entfernen, Schema-Gate | die leeren DBs der Kodi-21- und Kodi-22-Builds von kodi-dev (heute 131/83 und 150/84) in `tests/fixtures/kodi_db/` (Vorschlag), dazu ein Gate-Test mit fehlender Spalte |
| **Koexistenz** | Fremdzeilen bleiben unverändert | siehe unten |
| Mapping, Secrets | Migrationen, UNIQUE-Regel, Dateimodus 600 | `tmp_path` |
| End-to-End | Wiedergabe, Dialoge, Widget-Signal, Skin-Vertrag | kodi-dev mit Kodi 21 und 22 und einem Jellyfin-12-Testserver |

**Koexistenz-Tests** (Vorschlag):

Die Fixture ist eine Kodi-DB mit:

- einem lokalen Film ohne Videoversion;
- einem PKC-artigen Film (`plugin://plugin.video.plexkodiconnect…`);
- einem Set gleichen Namens wie eine Jellyfin-Sammlung;
- einer Person und einem Genre gleichen Namens;
- ab Schritt 2 einem Musik-Künstler gleichen Namens.

Szenarien:

- erster Sync;
- Update;
- Entfernen;
- „Neu aufbauen“;
- Verbindung entfernen;
- unbekannte Schema-Version.

Prüfung: Ein Hash über alle Fremdzeilen und deren Links ist vorher und nachher gleich. Bei unbekannter Schema-Version ist die DB byte-gleich.

**Fork-Tests als Spezifikation** (entschieden: Weg B). Diese Tests aus `/workspaces/jellyfin-kodi/tests/` werden zuerst übersetzt und müssen grün werden:

- `test_playback_reporting.py`
- `test_playback_callbacks.py`
- `test_monitor_stop.py`
- `test_resume_reset.py`
- `test_media_segments.py`
- `test_skin_segments.py`
- `test_token_renewal.py`
- `test_api_artwork.py`

**Installation und Test durch den Owner** (Vorschlag):

- Ein eigenes Kodi-Profil „Jellybear“ auf der Box. Es hat eigene Video- und Musik-DB und eigene Add-on-Daten, deshalb stören sich jellyfin-kodi und Jellybear dort nicht.
- Installation als ZIP; später über kodi-repo.
- Ein zweiter Durchlauf im Hauptprofil neben PKC prüft die Koexistenz echt.

Messpunkte je Version:

- Dauer des ersten Syncs der eigenen Bibliothek;
- Zeit vom OK bis zum Bild;
- Zeit, bis eine Änderung im Jellyfin-Web in Kodi sichtbar ist (Ziel unter 10 s);
- keine Ruckler beim Sync während Wiedergabe.

---

## 11. Offen für den Builder

- IPC zwischen Plugin und Service (Socket oder Property-Ticket); Ziel 500 ms.
- Genaue `fields`-Listen je Typ und das Geräteprofil für PlaybackInfo.
- Seitengröße und Fetcher-Zahl: messen auf dem AM6B.
- Pro Fall JSON-RPC oder SQL, wo 7.4 Spielraum lässt; vor allem bei einzelnen Löschungen (`VideoLibrary.Remove*`).
- Leer-Scan-Signal für Musik und auf Kodi 22 bestätigen; sonst einen anderen ereignisauslösenden Aufruf finden. Nie einen vollen Scan.
- Schema-Unterschiede 131 → 143/150/151 und 83 → 84/85 im Detail und die Spaltenliste des Gates (Quelle: `/workspaces/xbmc`, Tags `21.3-Omega`, `22.0a3-Piers`, `22.0rc2-Piers`, `master`).
- Struktur der Plugin-Menüs ab Schritt 3.
- String-IDs, Übersetzung (en_gb, de_de), Hilfetexte zu jeder Option.
- Ob `obj_map.json` aus jellyfin-kodi als Datei übernommen oder in Python-Mappings übersetzt wird.

---

## 12. Was portiert wird

| Teil | Quelle | Form |
|---|---|---|
| SQL MyVideos131 | `jellyfin_kodi/objects/kodi/queries.py`, `kodi.py`, `movies.py`, `tvshows.py` | SQL-Texte übernehmen. `max(id)`-Abfragen ersetzen, `OR REPLACE` prüfen. |
| SQL und Regeln MyMusic83 | `objects/kodi/queries_music.py`, `objects/kodi/music.py`, `objects/music.py` | Regeln übernehmen, Künstler nach Koexistenz-Regel 3 |
| Feldzuordnung | `objects/obj_map.json` | übernehmen |
| Änderungsabgleich | `full_sync.py:400-424`, `objects/utils.py` | Regel übernehmen |
| Reporting-Randfälle | `player.py`, Fork-Commits `66231965`, `e3347787`, `4aac749a`, `fcc0f2d7`, `b0721696`, `32620710` | als Zustandsautomat neu, Tests als Spezifikation |
| Resume-Reset | `monitor.py`, Commits `a1e3a99d`, `a4aa344e`, `2cb1c0a7` | Regel übernehmen |
| Segmente | `player.py:620-940`, Commits `969bada3`, `fb66cd0b`, `d52d075c` | reine Funktionen |
| Anmeldung, Quick Connect, Token-Erneuerung | `jellyfin/connection_manager.py`, `jellyfin/api.py:590-640` | Abläufe übernehmen, auf 12.x-Endpunkte |
| Artwork-Breiten | `helper/api.py:60-130` | Werte übernehmen |
| LAN-Suche | JellyCon `resources/lib/server_detect.py` | Protokoll übernehmen |

Nicht portiert wird alles, was evaluation.md 6.1 als Legacy aufführt.
