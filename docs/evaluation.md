# Jellybear – Evaluation

Stand: 2026-11-29. Nur Bewertung, kein Code.

Grundlage:

- jellyfin-kodi-Fork (`/workspaces/jellyfin-kodi`, `release`, 82 eigene Commits seit `4ab15009`)
- JellyCon-Fork (`/workspaces/jellycon`, `release`, 41 eigene Commits seit `28dafd43`)
- PKC (`/workspaces/plexkodiconnect`) zum Vergleich
- Kodi-Quellen `/workspaces/xbmc`: 21.3 (MyVideos131, MyMusic83); Kodi 22: `22.0a3-Piers` = 143/84, `22.0rc2-Piers` = 150/84 (Standard in kodi-dev), `master` = 151/85
- Skin-Vertrag für Segmente: `/workspaces/nightcity-segments/docs/segments.md`.
  Im `main` der Skin liegt die Datei nicht.
- Jellyfin-OpenAPI `stable` (12.4.0, Stand 26.10.2026) von `api.jellyfin.org/openapi/`, Release Notes 12.0

**Ziele (vom Owner festgelegt):** Kodi 21 und 22. Jellyfin-Server nur 12.x, keine Kompatibilität zu 10.x.

Legende:

| Wertung | Bedeutung |
|---|---|
| **Keep** | in die erste Testversion |
| **Später** | sinnvoll, aber nach der ersten Version |
| **Drop** | fällt weg |
| **Auto** | Verhalten bleibt, aber ohne Option; das Add-on entscheidet selbst |

Abkürzungen: **JK** = jellyfin-kodi, **JC** = JellyCon.

---

## 1. Funktionen

### 1.1 Bibliothek und Sync

| Funktion | Woher | Wertung | Grund |
|---|---|---|---|
| Sync von Filmen in die Kodi-DB | JK | **Keep** | Kern des Add-ons. |
| Sync von Serien, Staffeln, Episoden | JK | **Keep** | Kern des Add-ons. |
| Sync von Musik (Künstler, Alben, Titel) | JK | Später (Schritt 2) | Muss sein, aber der Writer für die Musik-DB ist der heikelste Teil. Er kommt nach dem Video-Writer. |
| Sync von Musikvideos | JK | Später (Schritt 2) | Klein, sobald der Video-Writer steht. Die Künstler-Logik kommt aus dem Fork (`6d4ab202`). |
| Gemischte Bibliotheken („Mixed:“) | JK | Später | Selten; als Filme und Serien getrennt abbilden. |
| Sammlungen/Boxsets → Kodi-Sets | JK | **Keep** | Billig, gehört zu Filmen. Kein eigener Menüpunkt „Boxsets neu laden“. |
| Favoriten als Kodi-Tag „Favorite movies“ | JK | Später | Gehört zum Kontextmenü „Favorit“. |
| Bibliothek auswählen, hinzufügen, entfernen, reparieren | JK | **Keep** (vereinfacht) | Pro Bibliothek nur Sync, Browse oder Aus. „Reparieren“ wird zu „Neu aufbauen“. |
| Update-Sync schreibt nur Geändertes (Etag/Checksumme) | JK-Fork | **Keep** | Darauf beruhen Schnelligkeit und geringe Schreiblast. |
| Live-Updates per Websocket (LibraryChanged, UserDataChanged) | JK | **Keep** | Darauf beruht „sofort sichtbar“. |
| Nachholen beim Start (Kodi Sync Queue) | JK | **Keep** (anders) | Ohne Server-Plugin, über `minDateLastSaved` und Zählabgleich. Siehe 4. |
| Gelöschtes am Server sofort entfernen | JK-Fork | **Keep** | |
| Kodi-Knoten und Playlists je Bibliothek (`views.py`) | JK | Später | Die Skin hat eigene Widgets. Später reichen wenige Knoten pro Bibliothek. |
| „Neue Inhalte“-Popup | JK, JC | Später | Nett, aber kein Kern. Dann ohne Optionen für die Dauer. |
| Fortschrittsbalken beim Sync | JK | **Auto** | Nur beim ersten Sync oder bei mehr als ca. 50 Änderungen. |
| Bildschirmschoner während Sync | JK | Drop | Corner Case. |
| Backup der Add-on-Daten | JK | Drop | Die Daten liegen am Server; die Add-on-DB lässt sich neu aufbauen. |
| Lokale Kodi-DB zurücksetzen | JK | **Keep** (als „Neu aufbauen“, Erweitert) | Rettungsanker. Löscht nur eigene Zeilen, nie die ganze DB (3.12). |
| Theme-Medien (Download für tvtunes) | JK | Drop | Totes Ökosystem (`script.tvtunes`). Später geht es eher über Skin-Properties. |
| Extras (Plugin-Liste) | JK, JC | Später | Kodi 21 kennt Extras in der DB (`videoversion`). Lohnt sich erst nach dem Kern. |
| Mehrere Versionen eines Films | JK | Später | Kodi-21-Videoversionen, wie JK sie schreibt. |
| Trailer (lokal oder YouTube) | JK, JC | **Keep** | Ein Feld in der DB, nichts weiter. |
| Personen/Cast mit Bildern | JK | **Keep** | Gehört in die DB. JK schreibt sie immer; `getCast` gilt nur für Plugin-Listen. |

### 1.2 Durchsuchen (Browse)

| Funktion | Woher | Wertung | Grund |
|---|---|---|---|
| Bibliothek dynamisch durchsuchen | JK (`browse`), JC | Später (Schritt 3) | Erst Sync. Browse heißt dann: die freigegebenen Bibliotheken durchgehen und Titel starten. |
| Jellyfin-Playlists durchsuchen und abspielen | JK, JC | Später (Schritt 3) | Vom Owner gewünscht. Video- und Musik-Playlists als Plugin-Liste, „Alle abspielen“ inklusive. |
| Weitere Server und Benutzer durchsuchen | JK | Später | Kommt mit Multi-Connection. |
| A–Z, Genres, Jahre, Tags, Seiten | JC | Drop (vorerst) | Browse geht den Ordnerbaum durch; Kodis Sortierung und Filter reichen. |
| Suche (Titel, Person) | JC | Drop (vorerst) | Für Browse nicht gebraucht. Für Sync-Bibliotheken erledigt das die Kodi-Suche. |
| Live-TV | JK, JC | Drop | Nicht gebraucht. Für Live-TV ist ein PVR-Add-on der richtige Weg. |
| Heimvideos, Fotos, Bücher | JK, JC | Drop (vorerst) | Nicht gefordert. |
| Widgets: zuletzt hinzugefügt, angefangen, nächste Folge | JK, JC | **Auto** | Für Sync-Bibliotheken liefert Kodi sie selbst (Smart Playlists, Skin-Widgets). Für Browse nicht gebraucht. |
| Widgets: zufällig, Empfehlungen, „Rewatch“ | JC | Drop | Corner Case. Zufällig kann die Skin selbst. |
| Hintergrundbild-Rotation, zufällige Filme als Properties | JC | Drop | Skin-Aufgabe. |
| Ansicht/Sortierung pro Inhaltstyp merken | JC | Drop | Macht Kodi bereits. |
| Skin klonen | JC | Drop | Legacy. |
| Server-Sitzungen anzeigen | JC | Drop | Gehört ins Jellyfin-Dashboard. |
| Geschwindigkeitstest | JC | Drop | Corner Case. Die Bitrate wird automatisch bestimmt (3.5). |
| Collage-Bilder über lokalen HTTP-Server | JC | Drop | Komplex, kaum Nutzen. |
| Listen-Cache mit Prüfung im Service | JC | Später (anders) | Für Browse: kurzer Cache im Speicher, invalidiert per Websocket. Kein Pickle. |
| Cast beim Öffnen der Info nachladen | JC | Später | Nur für Browse. Abschaltbar über den Skin-Property-Weg (`JellyCon.SkipInfoLoad`). |

### 1.3 Wiedergabe

| Funktion | Woher | Wertung | Grund |
|---|---|---|---|
| Direct Stream über HTTP (`/Videos/{id}/stream?static=true`) | JK, JC | **Keep** | Standardweg; Kodi spielt fast alles. |
| Transkodieren, wenn der Server es verlangt | JK, JC | **Keep** (Auto) | PlaybackInfo mit Geräteprofil; der Server entscheidet. Keine Codec-Schalter. |
| Transkodieren erzwingen (Kontextmenü) | JK, JC | Später | Selten nötig. |
| Native Pfade (SMB/NFS) statt HTTP | JK, JC | Drop | Owner: nur HTTP. Kein Pfadmodus, auch nicht später, außer auf Wunsch. |
| Pfadersetzung Server-Pfad → Kodi-Pfad | JK | Drop | Gehört zum Pfadmodus. |
| DVD/BD-Ordner (VIDEO_TS, BDMV) | JK, JC | **Auto** | Über HTTP liefert der Server den Stream bzw. transkodiert. Kein Sonderweg. |
| `.strm` am Server | JC | Später | Selten; einfach durchreichen. |
| Externe Untertitel | JK, JC | **Keep** (Auto) | Immer an; Download bzw. URL an `setSubtitles`. |
| Audio-/Untertitelwahl vor dem Transkodieren | JK | **Auto** | Server-Defaults und Kodi-Einstellungen. Ein Dialog nur bei „Transkodieren erzwingen“. |
| Eingebrannte Untertitel erlauben | JK | **Auto** | Nur der Server weiß, ob nötig. |
| Wiedergabe-Reporting (Start, Fortschritt, Pause, Stopp) | JK, JC | **Keep** | Mit den Fixes des Forks (3.5). |
| Gesehen, Fortsetzen in beide Richtungen | JK | **Keep** | Sofort lokal (3.5). |
| Fortsetzposition zurücksetzen (Kodi → Server) | JK-Fork, JC-Fork | **Keep** | Inklusive PlayedItems-Fallback. |
| Zurückspringen beim Fortsetzen | JK, JC | Später | Kodi kann das nicht selbst. Wenig Aufwand, aber nicht Kern. |
| Cinema-Modus (Trailer/Intros vorweg) | JK, JC | Später | Wird genutzt, aber nicht Kern. |
| Nach dem Ansehen löschen anbieten | JK, JC | Drop | Riskant, Corner Case. |
| Nächste Folge abspielen (eigener Dialog) | JC | **Auto** | Die Skin zeigt den Prompt über `outro`. Sonst spielt die Kodi-Playlist weiter. |
| Up Next-Integration | JK | Später (Auto) | Nur, wenn `service.upnext` installiert ist und die Skin keine Segmente macht. |
| Media Segments: Skip-Knöpfe über den Skin-Vertrag | JK-Fork, JC-Fork | **Keep** | Pflicht. |
| Media Segments: automatisch überspringen | JK, JC | **Keep** | Je Typ wählbar. |
| Eigener Skip-Dialog (ohne Skin-Unterstützung) | JK, JC | Später | Nur für fremde Skins. Erst Nightcity. |
| Kapitel | – | **Keep** (Auto) | Siehe 3.6. Kodi liest die Kapitel aus dem Container. Die Kapitelbilder kommen vom Server. |
| Fernsteuerung aus Jellyfin (Play, Playstate, Befehle) | JK, JC | Später | Websocket steht dann schon; die Befehle sind dann wenig Aufwand. |
| Bildschirmschoner stoppt Wiedergabe / wechselt Benutzer | JC | Drop | Corner Case. |
| Play-Queue-Limit | JC | **Auto** | Fester Wert. |
| Instant Mix, Shuffle, „Alle abspielen“ | JC | Später | Für Musik in Schritt 2. |

### 1.4 Kontextmenü

| Aktion | Woher | Wertung | Grund |
|---|---|---|---|
| Gesehen / nicht gesehen | JC | **Auto** | Bei Sync-Items macht das Kodis eigenes Menü. Jellybear meldet es dem Server. |
| Fortsetzposition zurücksetzen | JC-Fork | **Auto** | Ebenso über Kodis eigenes Menü. |
| Favorit setzen / entfernen | JK, JC | Später | Häufig genutzt. Kommt mit dem Favoriten-Tag. |
| Metadaten am Server aktualisieren | JK, JC | Später | Admin-Aktion. |
| Zur Playlist hinzufügen (Jellyfin) | JK-Fork | Später | |
| Zur Kodi-Playlist hinzufügen | JC | Drop | Macht Kodi selbst. |
| Löschen am Server | JK, JC | Drop | Gefährlich, Corner Case. Wenn überhaupt, unter Erweitert. |
| Transkodieren erzwingen | JK, JC | Später | |
| Zur Staffel / Serie gehen | JC | **Auto** | Macht Kodi bei Sync-Items. |
| Trailer abspielen | JC | **Auto** | Macht Kodi bei Sync-Items. |
| Extras zeigen | JC | Später | |
| Ausblenden (Tag `hide-<user>`) | JC | Drop | Eigenwilliger Mechanismus. |
| „Als Standardansicht setzen“ | JC | Drop | |
| Info | JC | **Auto** | Kodi. |

### 1.5 Verbindung und Benutzer

| Funktion | Woher | Wertung | Grund |
|---|---|---|---|
| Server im LAN finden (UDP 7359) | JK, JC | **Keep** | Größter Komfortgewinn bei der Einrichtung. |
| Anmeldung mit Benutzer und Passwort | JK, JC | **Keep** | |
| Quick Connect | JK | **Keep** | |
| Passwort merken, Token erneuern | JK-Fork, JC-Fork | **Keep** | Siehe 3.8. |
| Benutzerliste des Servers zum Antippen | JK, JC | **Keep** | Öffentliche Benutzer anzeigen; spart Tipparbeit. |
| Mehrere Verbindungen (Server + Benutzer) | – | Später (Schritt 2) | Neu. Das Datenmodell ist ab Tag 1 darauf ausgelegt. |
| Benutzer wechseln (JC) | JC | **Auto** | Wird zu: Verbindung hinzufügen. |
| Zusätzliche Benutzer in der Sitzung | JK | Drop | Jellyfin-Sitzungsfeature, kaum genutzt. |
| Gerätename, Geräte-ID | JK, JC | **Auto** | Name = Kodi-Gerätename. Die ID wird einmal erzeugt; kein Menüpunkt „neue ID“. |
| Hinweise: Willkommen, Server offline, Neustart | JK | **Auto** | Nur „Server nicht erreichbar“, einmal pro Ausfall. |
| Add-on-Dienst neu starten | JK | **Auto** | Ein Neustart nach Änderungen geschieht von selbst. |

---

## 2. Optionen

### 2.1 jellyfin-kodi (`resources/settings.xml`, 878 Zeilen)

| ID(s) | Label (en) | Wertung | Grund |
|---|---|---|---|
| `username`, `serverName`, `server` | Username, Server name, Server address | **Auto** | Gehört zur Verbindung, nicht in die Settings. |
| `sslverify` | Verify connection | **Keep** | Pflicht; pro Verbindung. |
| `offerSavePassword` | Offer to save the password | **Keep** (anders) | Pro Verbindung „Passwort merken“, Default an. Kein Frage-Dialog. |
| `deviceNameOpt`, `deviceName` | Use alternate device name | **Auto** | Kodi-Gerätename. Override höchstens unter Erweitert. |
| `kodiCompanion` | Enable Kodi Sync Queue | Drop | Jellybear braucht das Plugin nicht (4.1). |
| `syncIndicator` | Notification if update count > | Drop | |
| `syncDuringPlay` | Sync during playback | **Auto** | Immer, aber gedrosselt während Wiedergabe. |
| `dbSyncScreensaver` | Screensaver during syncs | Drop | |
| `useDirectPaths` | Playback mode | Drop | Nur HTTP. |
| `limitIndex`, `limitThreads` | Paging, download threads | **Auto** | Feste, gemessene Werte. |
| `artSizePoster`, `artSizeThumb`, `artSizeFanart`, `artSizeLogo` | Poster/Still/Fanart/Logo width | Drop (Auto) | Breite folgt der GUI-Auflösung, wie heute bei Wert 0. `imageres` regelt den Rest. |
| `maxArtResolution`, `artSizeMigrated`, `artSizeApplied` | (versteckt) | Drop | Interner Zustand gehört nicht in Settings. |
| `enableMusic` | (versteckt) | Drop | Folgt aus der Bibliothekswahl. |
| `enableCinema`, `askCinema` | Cinema mode | Später | |
| `playFromStream` | Force HTTP playback | **Auto** | HTTP ist der Default. |
| `playFromTranscode` | Force transcode | Drop | Gibt es nur als Kontextmenü-Aktion. |
| `maxBitrate` | Max stream bitrate | Später (Erweitert) | Default unbegrenzt; siehe 3.5. |
| `enableExternalSubs` | External subtitles | **Auto** | Immer an. |
| `videoPreferredCodec`, `transcode_h265`, `transcode_h265_rext`, `transcodeHi10P`, `transcode_mpeg2`, `transcode_vc1`, `transcode_vp9`, `transcode_av1` | Codec-Schalter | Drop (Auto) | Ein Geräteprofil beschreibt, was Kodi abspielt. Codec-Schalter betreffen höchstens 1 % der Nutzer. |
| `audioPreferredCodec`, `audioBitrate`, `audioMaxChannels` | Audio beim Transkodieren | Drop (Auto) | AAC/AC3 stereo bzw. 5.1 nach Kodis Audio-Ausgabe. |
| `skipDialogTranscode` | Audio/subtitle selection | Drop | |
| `allowBurnedSubs` | Allow burned subtitles | **Auto** | |
| `resumeJumpBack` | Jump back on resume | Später | Eine Option, Default 10 s. |
| `offerDelete`, `deleteTV`, `deleteMovies` | Offer delete | Drop | |
| `markPlayed` | (versteckt, 90) | **Auto** | Der Server entscheidet; siehe 3.5. |
| `mediaSegmentsEnabled` | Enable segment skipping | Drop | Bleibt pro Typ als „Nichts“. |
| `enableUpNext` | UpNext integration | **Auto** | Nur, wenn installiert und die Skin keine Segmente macht. |
| `skipIntroductionMode`, `skipCreditsMode`, `skipRecapMode`, `skipPreviewMode`, `skipCommercialMode` | Introduction/Credits/… | **Keep** | Je Typ: Knopf, automatisch überspringen oder nichts. |
| `enableContext`, `enableContextTranscode`, `enableContextDelete`, `skipContextMenu` | Kontextmenü-Schalter | Drop | Das Menü zeigt nur sinnvolle Einträge. Löschen entfällt. |
| `additionalUsers` | Permanent users | Drop | |
| `connectMsg`, `offlinetMsg`, `restartMsg`, `displayMessage` | Meldungen | **Auto** | Nur die Offline-Meldung, entprellt. |
| `syncProgress` | Progress bar if update count > | **Auto** | |
| `newContent`, `newvideotime`, `newmusictime` | New content popup | Später | Höchstens ein Schalter, ohne Dauer. |
| `maxDaysInNextEpisodes`, `ignoreSpecialsNextEpisodes` | Next episodes | Drop | Kodi-eigene Next-Up-Logik für Sync-Bibliotheken. |
| `getCast` | Include people (slow) | **Auto** | Browse lädt Personen nur in der Info. |
| `remoteControl` | Remote control | Später | Dann Default an, ohne Schalter. |
| `logLevel`, `maskInfo` | Log level, mask | **Auto** | Folgt Kodis Debug-Logging. Tokens werden immer maskiert. |
| `resetLocalKodiDatabase` | Reset local Kodi database | **Keep** (Erweitert, anders) | Als „Bibliothek neu aufbauen“, nur für eigene Zeilen (3.12). |
| `generateNewDeviceId` | New device Id | Drop | |
| `enableAddon` | Enable Jellyfin for Kodi | Drop | Kodi kann Add-ons deaktivieren. |
| `restartJellyfinForKodi` | Restart | Drop | |
| `startupDelay` | Startup delay | **Auto** | Warten, bis das Netz da ist (Backoff). |
| `backupPath`, `createBackup` | Backup | Drop | |
| `LastIncrementalSync`, `SyncInstallRunDone`, `groupedSets`, `platformDetected` | (Zustand) | Drop | Zustand gehört in die Add-on-DB. |

### 2.2 JellyCon (`resources/settings.xml`, 1179 Zeilen)

| ID(s) | Label (en) | Wertung | Grund |
|---|---|---|---|
| `action_detect_server`, `ipaddress`, `protocol`, `port`, `server_address` | Server | **Auto** | Gehört zur Verbindung, mit LAN-Suche. |
| `verify_cert` | Verify HTTPS certificate | **Keep** | Pro Verbindung. |
| `action_change_user`, `username`, `save_user_to_settings` | User | **Auto** | Gehört zur Verbindung. |
| `allow_password_saving` | Offer to save the password | **Keep** (anders) | Wie bei JK. |
| `play_cinema_intros` | Cinema intros | Später | |
| `max_stream_bitrate`, `force_max_stream_bitrate` | Bitrates | Später (Erweitert) | Eine Option statt zwei. |
| `allow_direct_file_play` | Direct file playback | Drop | Nur HTTP. |
| `force_transcode_h265`, `force_transcode_mpeg2`, `force_transcode_msmpeg4v3`, `force_transcode_mpeg4`, `force_transcode_av1` | Force transcode … | Drop | Geräteprofil. |
| `direct_stream_sub_select` | External subtitle prompt | Drop | |
| `playback_max_width`, `playback_video_force_8` | Max width, 8 bit | Drop (Auto) | Aus Kodis Anzeige ableiten. |
| `audio_codec`, `audio_playback_bitrate`, `audio_max_channels` | Audio transcode | Drop (Auto) | |
| `max_play_queue` | Max play queue | **Auto** | |
| `play_next_trigger_time`, `promptPlayNextEpisodePercentage`, `promptPlayNextEpisodePercentage_prompt` | Play next | **Auto** | Skin-Prompt über `outro`. |
| `promptDeleteEpisodePercentage`, `promptDeleteMoviePercentage` | Delete prompt | Drop | |
| `forceAutoResume` | Auto resume | **Auto** | Kodi fragt selbst (Fortsetzen/Von vorne). |
| `jump_back_amount` | Jump back seconds | Später | Wie `resumeJumpBack`. |
| `stopPlaybackOnScreensaver`, `changeUserOnScreenSaver` | Screensaver actions | Drop | |
| `cacheImagesOnScreenSaver`, `cacheImagesOnScreenSaver_interval` | Cache artwork | Drop | Kodi cacht beim Anzeigen. Siehe 3.3. |
| `addCounts`, `addResumePercent`, `addSubtitleAvailable`, `hide_x_filtered_items_count` | Label-Zusätze | Drop | Die Skin zeigt das über ListItem-Properties. |
| `include_overview`, `include_media`, `add_user_ratings`, `include_people` | Felder | **Auto** | Immer alles, was die Skin braucht. Personen nur in der Info. |
| `info_load_people` | Load cast on info | Später (Auto) | Über Skin-Property statt Option. |
| `hide_unwatched_details` | Hide unwatched episode details | Drop | Kodi hat eine eigene Einstellung dafür. |
| `episode_name_format` | Episode name format | Drop | |
| `group_movies` | Group into collections | **Auto** | Kodi-Einstellung „Filmsets anzeigen“. |
| `flatten_single_season` | Flatten single season | **Auto** | Kodi-Einstellung. |
| `show_all_episodes` | All episodes item | **Auto** | Kodi-Einstellung. |
| `show_empty_folders`, `hide_watched` | Folders, watched | **Auto** | Kodi-Filter. |
| `rewatch_days`, `rewatch_combine` | Rewatch | Drop | |
| `moviePageSize`, `showPageSize`, `show_x_filtered_items` | Paging | **Auto** | |
| `widget_select_action` | Widget select action | Drop | Skin bzw. Kodi „Standardaktion“. |
| `interface_mode` | Interface mode | Drop | |
| `artSizePoster`, `artSizeThumb`, `artSizeFanart`, `artSizeLogo` | Art widths | Drop (Auto) | Wie bei JK. |
| `intro_skipper_action`, `credit_skipper_action`, `commercial_skipper_action`, `preview_skipper_action`, `recap_skipper_action` | Action to take | **Keep** | Wie die Skip-Modi von JK. |
| `*_skipper_start_offset`, `*_skipper_end_offset` (10 Settings) | Offsets | Drop | Corner Case. Feste 0 s / 1 s. |
| `websocket_enabled` | Remote control | **Auto** | Websocket ist immer an. |
| `override_contextmenu` | Use JellyCon context menu | Drop | |
| `background_interval`, `random_movie_refresh_interval` | Background, random | Drop | |
| `new_content_check_interval`, `simple_new_content_check` | New content check | **Auto** | Websocket ersetzt das Polling. |
| `deviceName` | Device name | **Auto** | |
| `http_timeout` | HTTP timeout | **Auto** | Feste Timeouts: Verbinden 5 s, Lesen 30 s. |
| `profile_count`, `log_timing`, `log_debug` | Profiling, logging | **Auto** | Debug folgt Kodi. Timing steht im Debug-Log. |
| `use_cache`, `use_cached_widget_data` | Cache | **Auto** | |
| `showLoadProgress`, `suppressErrors` | Progress, errors | **Auto** | |
| `speed_test_data_size`, `server_speed_check_data` | Speed test | Drop | |
| `view-movies`, `view-tvshows`, `view-seasons`, `view-episodes`, `view-sets` | View IDs | Drop | Kodi merkt sich Ansichten. |
| `sort-Movies`, `sort-BoxSets`, `sort-Series`, `sort-Seasons`, `sort-Episodes` | Sorting | Drop | Kodi merkt sich Sortierung. |

Bilanz: rund 200 Optionen in beiden Forks. Davon bleiben in der ersten Version 8 sichtbare.

### 2.3 Vorschlag für die erste Version

Verbindungen und Bibliotheken liegen nicht in `settings.xml`. Sie sind Listen; Kodi-Settings können keine Listen. Sie kommen in einen Dialog des Add-ons, der aus den Einstellungen mit einer Aktion geöffnet wird.

**Verbindungen** (Dialog „Verbindungen verwalten“)

| Element | Label | Default |
|---|---|---|
| Aktion | Verbindung hinzufügen | – |
| Schritt 1 | Server: [gefundene Server] / Adresse eingeben | gefundener Server, falls genau einer |
| Schritt 2 | Anmelden mit: Quick Connect / Benutzername und Passwort | Quick Connect, wenn der Server es anbietet |
| je Verbindung | Passwort merken | an |
| je Verbindung | HTTPS-Zertifikat prüfen | an (nur bei `https://` sichtbar) |
| je Verbindung | Verbindung entfernen | – |

Hilfetext zu „Passwort merken“: *„Meldet Jellybear wieder an, wenn der Server die Anmeldung beendet hat. Das Passwort liegt unverschlüsselt in den Add-on-Daten.“*

**Bibliotheken** (Dialog, je Verbindung)

| Element | Label | Default |
|---|---|---|
| je Bibliothek | ‹Name›: Synchronisieren / Durchsuchen / Aus | Synchronisieren für Filme, Serien, Musik, Musikvideos der ersten Verbindung; Aus für andere Typen |
| Hinweis | „Schon über ‹Verbindung› gewählt“ (ausgegraut) | wenn eine andere Verbindung zum selben Server die Bibliothek schon gewählt hat (3.7) |

In v1 gibt es nur Synchronisieren oder Aus. Durchsuchen kommt in Schritt 3, zusammen mit einem Eintrag „Playlists“ je Verbindung.

**Wiedergabe** (`settings.xml`)

| ID | Label | Default |
|---|---|---|
| `segments.intro` | Intro | Knopf zeigen |
| `segments.recap` | Rückblick | Knopf zeigen |
| `segments.outro` | Abspann | Knopf zeigen |
| `segments.preview` | Vorschau | Nichts |
| `segments.commercial` | Werbung | Automatisch überspringen |

Werte je Typ: *Knopf zeigen / Automatisch überspringen / Nichts*.

**Entschieden (Owner, 2026-11-29):** diese Defaults gelten. Gegenüber JK (Rückblick und Werbung aus) ändern sie Rückblick auf „Knopf zeigen“ und Werbung auf „Automatisch überspringen“. Der Knopf erscheint nur mit einer Skin, die den Segment-Vertrag erfüllt. Fehlt sie, bedeutet „Knopf zeigen“ in v1 „Nichts“; der eigene Dialog kommt später.

**Erweitert** (`settings.xml`, Level „Experte“)

| ID | Label | Default |
|---|---|---|
| `playback.maxbitrate` | Höchste Bitrate | Unbegrenzt. Ab Schritt 3. |
| `library.rebuild` | Bibliothek neu aufbauen … (Aktion) | – |

Selbst erkennen und vorschlagen:

| Sonderfall | Erkennung | Vorschlag an den Nutzer |
|---|---|---|
| Server älter als 12 | `GET /System/Info/Public` → `Version` | klare Meldung beim Anmelden (3.11) |
| Zertifikatsproblem | `SSLError` mit `CERTIFICATE_VERIFY_FAILED` bzw. self-signed beim Anmelden | „Das Zertifikat des Servers ist nicht vertrauenswürdig (selbst signiert?). Trotzdem verbinden?“ Setzt den Schalter nur für diese Verbindung. |
| Transkodieren | PlaybackInfo mit Geräteprofil; Server liefert `TranscodingUrl` | Kein Dialog; ein Hinweis im Log. |
| Bitrate unterwegs | Serveradresse außerhalb privater Netze und `RemoteClientBitrateLimit` des Servers | Bitrate automatisch begrenzen. Option nur unter Erweitert. |
| Skin mit Segmenten | `segments.skin == xbmc.getSkinDir()` | kein eigener Dialog |
| Up Next | `System.HasAddon(service.upnext)` und keine Segment-Skin | später: Daten an Up Next senden |
| Token widerrufen / Benutzer gesperrt | 401 nach gültigem Token | mit gemerktem Passwort neu anmelden (Backoff); sonst eine Meldung mit „Neu anmelden“ |

---

## 3. Technische Bewertung

### 3.1 Kodi-DBs direkt schreiben

| Weg | Tempo | Bewertung |
|---|---|---|
| SQL direkt in MyVideos/MyMusic (JK, PKC) | Tausende Items pro Minute. Engpass ist HTTP, nicht SQLite. | Einziger Weg mit nativer Bibliothek, Widgets, Smart Playlists und Fortsetzen. |
| `.strm` + `.nfo` schreiben, Kodi scannen lassen | Langsam: Datei-I/O plus Kodi-Scan, Minuten bis Stunden. | Keine Kontrolle über IDs. Gesehen-Status muss trotzdem per JSON-RPC nach. Drop. |
| JSON-RPC | – | Kann keine Items anlegen, nur bestehende ändern (`VideoLibrary.Set*Details`). Für einzelne Gesehen- und Fortsetz-Änderungen trotzdem gut: Kodi meldet sie selbst, und die Widgets laden neu (4.6). |
| Nur Plugin-Listen (JC) | schnell genug pro Liste | Keine Kodi-Bibliothek. Taugt nur für Browse. |

**Empfehlung:** direkt schreiben, wie JK. Mit folgenden Regeln:

- IDs über `cursor.lastrowid` statt `SELECT max(id)+1`. Heute stehen 17 solche Abfragen in `jellyfin_kodi/objects/kodi/queries.py:7-55` und `queries_music.py:2-14`. Sie kosten je eine Abfrage und laufen gegen Kodis eigene Schreiber.
- Kurze Transaktionen: eine pro Seite mit ca. 100 Items. Das macht JK schon (`full_sync.py:331`). Kodi schreibt Playcounts parallel; lange Sperren blockieren dessen UI.
- WAL nicht selbst einschalten (`database/__init__.py:57-60` tut es). Kodi entscheidet über das Journal. SQLite-Timeout 30 s plus Retry.
- DB-Datei über `special://database/` und die Kodi-Version finden, nicht über `UpdateLibrary(video)` und die höchste Dateinummer (`database/__init__.py:105-138`).
- Kodi danach nicht per `UpdateLibrary(video)` anstoßen (`library.py:286-296`). Das startet einen echten Scan aller Quellen, nur damit Kodi danach `OnScanFinished` meldet und Widgets neu lädt. Es geht ohne Scan; siehe 4.6.
- MySQL/MariaDB als Kodi-DB: Drop. Jellyfin ist die gemeinsame DB; jede Kodi-Box synchronisiert selbst.

### 3.2 Erster Sync und Fehler pro Item

Woher Änderungen kommen und wie sie im Hintergrund ankommen, steht in Abschnitt 4. Hier geht es um den Weg in die DB.

**Erster Sync großer Bibliotheken:**

- Seiten zu 100–200 Items mit genau den nötigen `Fields`; 2–3 parallele Abrufe, ein Schreiber.
- Pro Seite eine Transaktion. Die Bibliothek füllt sich sichtbar.
- Neueste zuerst (`SortBy=DateCreated`), damit „zuletzt hinzugefügt“ sofort stimmt.
- Fortsetzbar über die letzte fertige Seite, wie JKs `RestorePoint`.
- Serien: Serie, dann Staffeln und Episoden pro Serie in einer Abfrage (`/Shows/{id}/Episodes`). Nicht eine Abfrage pro Staffel.
- Jede `/Items`-Abfrage nennt `parentId`, `includeItemTypes` und `recursive=true` ausdrücklich. 12.0 hat das Verhalten von `recursive` bei Filtern geändert (3.11).

**Fehler pro Item:**

- Heute bricht in JK jede Ausnahme außer HTTP 404 die ganze Bibliothek ab. Siehe `full_sync.py:361-382` (nur 404 wird abgefangen) und `full_sync.py:303-311` (Dialog + `raise`). Daneben steht ein TODO in `full_sync.py:291`.
- Jellybear: jedes Item in einem `SAVEPOINT`. Bei Fehler `ROLLBACK TO` das Item, Eintrag in eine Tabelle `failed(item, connection, error, tries)`, weiter.
- Fehlgeschlagene Items werden beim nächsten Lauf erneut versucht. Nach 3 Fehlschlägen erscheint ein Hinweis im Add-on-Menü „3 Titel konnten nicht übernommen werden“.
- Netzwerk- und Auth-Fehler sind keine Item-Fehler. Sie pausieren den Sync der Verbindung.

### 3.3 Artwork

| Thema | Empfehlung |
|---|---|
| URL-Form | `/Items/{id}/Images/{Type}/{Index}?tag={ImageTag}&maxWidth={w}`. Mit dem Tag ändert sich die URL, wenn sich das Bild ändert; Kodis Texture-Cache holt es dann neu. Ohne Tag bleibt ein altes Bild im Cache. |
| `maxWidth` | Automatisch aus der GUI-Höhe, wie der Fork (`helper/api.py:66-110`, Werte `ART_AUTO_1080`). Spart am Server und im Netz; ohne `maxWidth` lädt Kodi das Original und skaliert erst lokal. |
| `quality`/`Format` | weglassen, wie der Fork. |
| GUI-Auflösung wechselt | Art-Schlüssel in der Add-on-DB merken. Bei Wechsel die URLs im Hintergrund umschreiben, wie der Fork `artSizeApplied`. Dann ein Neuladen der Listen auslösen. |
| `imageres`/`fanartres` | Kodis Sache in `advancedsettings.xml`. Begrenzt, was in den Cache kommt. Keine Add-on-Option. |
| Vorab-Cachen (JC) | Drop. Kodi cacht beim ersten Anzeigen; Vorab-Cachen kostet Speicher auf kleinen Boxen. |
| Personenbilder | Gleiche URL-Regel, Breite fest auf die Thumb-Größe. |

### 3.4 Caching und Buffering

| Was | Wo |
|---|---|
| Stream-Puffer (`<cache>`: `memorysize`, `readfactor`, `buffermode`) | Kodi `advancedsettings.xml`, nicht das Add-on. Höchstens ein Hinweis in der Doku. |
| Texture-Cache | Kodi |
| HTTP Keep-Alive, ein `requests.Session` pro Verbindung | Add-on. Spart den TLS-Handshake pro Abfrage. |
| Metadaten für Sync | Add-on-DB (`jellybear.db`): Mapping, Etag, Wasserstände, Fehler |
| Metadaten für Browse | Add-on, im Service-Speicher mit TTL. Invalidiert per Websocket. Kein Pickle auf Platte (JC `datamanager.py:14`, `65-160`). |
| PlaybackInfo | Nicht cachen. Sitzungsgebunden. |

### 3.5 Wiedergabe

**Startzeit.** Der Pfad in der DB bestimmt sie.

| Pfad in der DB | Start | Bewertung |
|---|---|---|
| `plugin://plugin.video.jellybear/play/{conn}/{item}` (wie JK, `objects/movies.py:274-282`) | Python-Interpreter startet, PlaybackInfo, `setResolvedUrl`. Typisch 0,3–1 s. | **Keep** für v1. Token bleibt aus der DB; Entscheidung pro Wiedergabe. |
| `http://127.0.0.1:{port}/play/{conn}/{item}` → 302 vom Service | kein Interpreterstart; ein lokaler Redirect | Später prüfen und messen. Untertitel müssen dann per `Player.setSubtitles` nach `onAVStarted` kommen. |
| Server-Stream-URL mit Token direkt | am schnellsten | Drop. Token in der DB, keine PlaySessionId, keine Transkodierung. |

Für den Plugin-Weg: der Einstiegspunkt importiert nur, was er zum Abspielen braucht. Die PlaybackInfo kommt aus dem schon laufenden Service über einen schnellen lokalen Kanal, nicht über eine neue HTTP-Sitzung. Messwert als Ziel für v1: unter 500 ms vom OK bis zum `setResolvedUrl` auf dem AM6B.

**Direct Play, Direct Stream, Transcode.**

- PlaybackInfo (`POST /Items/{id}/PlaybackInfo`) mit einem Geräteprofil „Kodi kann alles“: alle Container, Video- und Audiocodecs, HDR/DV, `MaxStreamingBitrate` nur bei Limit.
- `SupportsDirectStream` → statische Stream-URL.
- Sonst `TranscodingUrl` vom Server.
- Keine Codec-Schalter. Wer nicht direkt abspielen kann, hat ein Kodi-Problem, kein Add-on-Problem.

**Reporting.**

- `POST /Sessions/Playing` beim Start, `/Sessions/Playing/Progress` alle 10 s und bei Pause, Seek, Spurwechsel, `/Sessions/Playing/Stopped` beim Stopp.
- Die Randfälle stecken heute im JK-Fork: keine negative Stopposition, keine Wiederholung eines abgewiesenen Reports (`66231965`); Stopp auf die Sekunde (`e3347787`); Abbruch, wenn die Wiedergabe beim Warten schon endete (`4aac749a`); sofort zurück bei fremder Wiedergabe (`fcc0f2d7`); Echo der eigenen Wiedergabe nicht scannen (`b0721696`); Playlist beim Stopp leeren (`32620710`, `77f82f32`).
- Tests dazu in `tests/test_playback_reporting.py`, `test_playback_callbacks.py`, `test_monitor_stop.py`. Diese Tests sind die Spezifikation für Jellybear.
- Gesehen: der Server entscheidet anhand seiner Grenzen (`MinResumePct`, `MaxResumePct`). Kodi zählt eigenständig ab 90 %. Nach dem Stopp liest Jellybear die UserData des Items vom Server und schreibt sie sofort in die Kodi-DB. So stimmen beide Seiten ohne Option.

**Fortsetzen und Zurücksetzen.**

- Server → Kodi: `UserDataChanged` per Websocket bringt die vollständigen UserData mit. Sie gehen sofort per JSON-RPC `Set*Details` an Kodi (4.6), ohne weitere Server-Abfrage.
- Kodi → Server: `VideoLibrary.OnUpdate` mit geändertem Resume/Playcount → `POST /UserItems/{id}/UserData` mit `PlaybackPositionTicks=0`. Bei 403/404 Fallback auf `PlayedItems`, wie Fork `a4aa344e`.
- Staffel-Resets erst nach Kodis Transaktion senden, nicht im Monitor-Callback (`2cb1c0a7`).
- Die Kodi-Anzeige ist dabei schon lokal aktuell. Es gibt keine Wartezeit, weil nichts auf den Server wartet.
- Die Minuten-Verzögerungen heute kommen aus dem 2-s-Polling (`38a4148b` behoben) und aus Bulk-Syncs. Websocket plus eigene Schreibwarteschlange vermeidet beides.

### 3.6 Segmente und Kapitel

**Segmente:**

- `GET /MediaSegments/{itemId}` beim Start; mit dem Ergebnis den Vertrag aus `segments.md` erfüllen. Properties `segments.provider`, `segments.item`, `segments.<type>.start/end` setzen, dann `NotifyAll(plugin.video.jellybear, segments)`.
- Nur die Typen setzen, die auf „Knopf zeigen“ stehen (`969bada3`).
- Automatisch überspringen erledigt das Add-on selbst, mit einem leichten Positions-Timer im Service. Kein eigener Thread pro Wiedergabe.
- Skip ans Dateiende führt in die nächste Datei (`fb66cd0b`, `d52d075c`).
- Die Logik ist im JK-Fork getestet (`tests/test_media_segments.py`, `test_skin_segments.py`). Sie lässt sich fast 1:1 als reine Funktion portieren.

**Kapitel:**

- Kodi liest Kapitel aus MKV/MP4, auch über HTTP. Dafür muss das Add-on nichts tun.
- Bei Transkodierung (HLS/TS) gehen sie verloren. Kodi hat keine Python-API, um Kapitel in den Player zu setzen.
- Kapitelbilder: die Skin baut sie heute selbst aus der Stream-URL (`kodi-skin-nightcity/scripts/nightcity.py:1642-1702`, Regex `JELLYFIN_STREAM`). Das bricht mit Plugin-Pfaden.
- **Empfehlung:** den Segment-Vertrag um Kapitel erweitern. Das Add-on setzt `chapters.count`, `chapters.<n>.start`, `chapters.<n>.name`, `chapters.<n>.thumb` (Server-URL) und benachrichtigt die Skin. Die Skin nimmt die Bilder von dort statt aus der URL. Klein, aber eine Vertragsänderung auf beiden Seiten.
- Kodi 22 bringt `Player.Bookmarks`. Laut Projektnotiz bleibt das ungenutzt, solange Kodi 21 läuft.

### 3.7 Mehrere Verbindungen

**Entschieden (Owner, 2026-11-29):**

- Eine Bibliothek eines Servers (Server-ID + Library-ID) ist nur einmal wählbar, als Synchronisieren oder als Durchsuchen. Das gilt über alle Verbindungen zu diesem Server.
- Bibliotheken verschiedener Server dürfen in dieselbe Kodi-Bibliothek synchronisieren.
- Ein Titel, den es auf zwei Servern gibt, erscheint in der ersten Version zweimal. Zusammenführen (z. B. als Kodi-Videoversionen über `uniqueid` IMDb/TMDb) kommt später und nur bei Bedarf.

Umsetzung:

- **Modell:** `Connection(id, server_id, server_url, user_id, token, verify_tls)`. Jedes Item in der Add-on-DB trägt `(connection_id, jellyfin_id) ↔ (kodi_type, kodi_id, kodi_file_id)`. Der Pfad in der Kodi-DB trägt die Verbindung (`plugin://…/play/{conn}/{item}`). Damit sind gleiche Titel verschiedener Server getrennte Zeilen.
- **Auswahl:** Die Add-on-DB hält `library_choice(server_id, library_id) → (connection_id, mode)` mit Eindeutigkeit auf `(server_id, library_id)`. Im Bibliotheks-Dialog einer zweiten Verbindung zum selben Server steht eine schon gewählte Bibliothek ausgegraut: „Schon über ‹Verbindung› gewählt“. Andere Bibliotheken desselben Servers sind frei wählbar.
- **Gesehen-Status:** gehört zum Item seiner Verbindung. Zwei Server mit demselben Titel haben getrennte Stände; Jellybear gleicht sie nicht ab.
- **Zwei Benutzer auf einer Box mit getrennten Gesehen-Ständen:** Kodi-Profile. Jedes Profil hat eigene DBs und eigene Add-on-Daten. Das ist nur ein Hinweis in der Doku.
- **Websocket:** einer pro Verbindung. Reporting geht über die Verbindung des spielenden Items.
- **Sets und Sammlungen:** Kodi-Sets werden über den Namen geteilt. Eine Sammlung „Alien“ von Server A und eine von Server B landen im selben Kodi-Set. Das ist erwünscht, und 3.12 regelt, wer das Set löschen darf.
- **Heute:** JK synchronisiert nur den ersten Server. `connect.py:57-82` behandelt `Servers[0]` als Hauptserver; `entrypoint/default.py:220` bietet die übrigen nur zum Durchsuchen an. `LastIncrementalSync` ist eine globale Einstellung (`library.py:516`). Das ist der tiefste Umbau, den der Fork bräuchte.

### 3.8 Token und Passwort

Der Vorschlag des Owners passt. Dazu:

| Punkt | Empfehlung |
|---|---|
| Ablage | `special://profile/addon_data/plugin.video.jellybear/secrets.json`, `os.chmod(0o600)`. Unter Android/Windows wirkt chmod kaum; trotzdem ehrlich „unverschlüsselt“ nennen. |
| Inhalt | pro Verbindung Token, optional Passwort. Server-URL und Benutzer stehen in `connections.json` oder der Add-on-DB, nicht in `secrets.json`. |
| Neu anmelden | Bei 401 einmal mit Passwort neu anmelden, dann Backoff (1, 5, 15, 60 min). Jellyfin sperrt Benutzer nach mehreren Fehlversuchen (`LoginAttemptsBeforeLockout`, Default nach Jellyfin-Doku 3 für Benutzer). Endlos-Retry kann das Konto sperren. |
| Quick Connect | Hat kein Passwort. Bei Widerruf eine Meldung „‹Verbindung›: bitte neu anmelden“ mit Aktion. |
| Logs | Token und Passwort immer maskieren, ohne Option. |
| Entfernen | Verbindung löschen → Secrets löschen und `POST /Sessions/Logout` versuchen. |
| Heute | JK speichert Passwort und Token gemeinsam in `data.json` (Commit `24832884`), JC in `auth.json` (`resources/lib/utils.py:197-224`). Beide ohne chmod. |

### 3.9 Kodi 21 und 22

| Thema | Kodi 21 (Omega) | Kodi 22 (Piers: a3 143/84, rc2 150/84, `master` 151/85) | Folge |
|---|---|---|---|
| Video-DB | MyVideos131 | MyVideos143 bis 151 | Writer mit expliziten Spaltenlisten. Neue Spalten haben Defaults. |
| `videoversion.itemType` | 0 = Version, 1 = Extra | ab v134: 1 = Version, 2 = Extra | Versionsabhängige Konstante |
| Neue Spalten | – | `sets.strOriginalSet`, `sets.strSortSet`, `seasons.plot`, `movie/tvshow.originalLanguage`, `tvshow.tagLine`, `streamdetails.strHdrDetail/iSource/iVersion/iFlags` | Optional befüllen (Staffel-Plot, HDR-Detail). Nicht Pflicht für v1. |
| URL-Encoding von Pfaden | – | v147 normalisiert Pfade | Plugin-Pfade ohne Sonderzeichen bauen (nur IDs) |
| Musik-DB | MyMusic83 | MyMusic84/85 | gleiche Regel |
| Python | 3.11 (CoreELEC, Android, Windows) | Windows-Build mit 3.14 | Code für 3.8+ ohne veraltete Module; regelmäßig mit 3.14 testen |
| Kapitel/Bookmarks | nur Bookmark-Dialog | `Player.Bookmarks` | siehe 3.6 |

**Empfehlung:** ein Adapter für Kodi 21 und einer für die Kodi-22-Familie. Ein Gate prüft die nötigen Tabellen und Spalten statt der Versionsnummer. Tests laufen gegen die leeren DBs der Kodi-21- und Kodi-22-Builds von kodi-dev.

### 3.10 Python und Abhängigkeiten

| Abhängigkeit | Empfehlung |
|---|---|
| HTTP | `script.module.requests` (im Kodi-Repo). Session-Pooling, Retry, TLS-Optionen. urllib geht, aber Keep-Alive und Retry müsste man selbst bauen. |
| Websocket | `script.module.websocket` (websocket-client). JK und JC nutzen es; bewährt. Mit `ws.keep_running`-Stopp, wie der JC-Fork (`b8b4a8d`). |
| `dateutil` | Drop. Ein kleiner Parser für Jellyfins Datumsformat (7 Nachkommastellen, `Z`). `fromisoformat` kann das erst ab 3.11. |
| `six`, `typing_extensions` | Drop |
| Tests | `pytest` außerhalb von Kodi, mit Stubs für `xbmc*`. JK hat 44 Testdateien als Vorlage. |

### 3.11 Jellyfin 12

**Was 12.x ist:**

- 12.0 erschien am 8. September 2026, mit neuem Versionsschema ohne „10.“-Präfix (PR #16758).
- Den Release Notes nach ist 12.0 das frühere 10.12; ausdrücklich steht das im PR nicht.
- Die aktuelle stabile OpenAPI ist 12.4.0 (26.10.2026).
- Direkte Upgrades gehen von 10.10.7 und 10.11.x. Beim ersten Start wird die Server-DB umgeschrieben, und ein voller Scan ist Pflicht.

**Änderungen, die Jellybear betreffen** (Release Notes 12.0, OpenAPI 12.4):

| Bereich | 12.x | Folge für Jellybear |
|---|---|---|
| Routen | `/emby/*` und `/mediabrowser/*` sind entfernt | nur Wurzelpfade (`/Items`, `/Users` …) |
| Anmeldung am API | alte Mechanismen sind standardmäßig aus: `api_key`, `X-Emby-Token`, `X-Emby-Authorization`, `X-MediaBrowser-Token` (PR #15559) | Header `Authorization: MediaBrowser Client="Jellybear", Device="…", DeviceId="…", Version="…", Token="…"`. In URLs, die Kodi selbst öffnet (Stream, Untertitel, Websocket), `ApiKey=`. Laut einem Bericht antwortet der Websocket auf `api_key=` mit 403 und auf `ApiKey=` mit 101. |
| Quick Connect | `GET /QuickConnect/Initiate` ist entfernt | `POST /QuickConnect/Initiate`, dann `GET /QuickConnect/Connect?secret=`, dann `POST /Users/AuthenticateWithQuickConnect`. Vorher `GET /QuickConnect/Enabled`. |
| `GetItems` | läuft jetzt asynchron und wendet `recursive` an, sobald Filter mit `includeItemTypes` gesetzt sind; das Ergebnis kann anders sein als unter 10.11 | `parentId`, `includeItemTypes` und `recursive` immer ausdrücklich setzen. Tests gegen einen echten 12-Server. |
| Sortierung | Name sortiert nach `SortName`/`CleanName` | Kodi bekommt `SortName` als `c10`/Sortiertitel; nichts zu tun |
| Bilder | werden nicht mehr über die Quellauflösung hinaus vergrößert. Parameter `tag`, `maxWidth`, `maxHeight`, `quality`, `format` sind da. | `maxWidth` ist sicher; ein kleines Bild bleibt klein (3.3) |
| Media Segments | `GET /MediaSegments/{itemId}?includeSegmentTypes=`, Typen `Intro`, `Outro`, `Recap`, `Preview`, `Commercial`, `Unknown` | ohne Fallback: kein 404-Zweig für alte Server |
| PlaybackInfo | `MediaSourceInfo.PlaybackPositionTicks` ist entfernt (PR #17327) | Fortsetzposition nur aus `UserData` |
| UserData | `GET/POST /UserItems/{id}/UserData`, `POST/DELETE /UserPlayedItems/{id}`, `POST/DELETE /UserFavoriteItems/{id}`. Gesehen-Status gilt jetzt für alle Versionen eines Films. | Resume-Reset über `POST /UserItems/{id}/UserData`; Fallback `DELETE /UserPlayedItems/{id}` |
| Delta-Abfragen | `/Items` kennt `minDateLastSaved` und `minDateLastSavedForUser` | Grundlage für das Nachholen (4.2) |
| Websocket | Nachrichten u. a. `LibraryChanged` (`ItemsAdded`, `ItemsUpdated`, `ItemsRemoved`, `FoldersAddedTo`, `FoldersRemovedFrom`, `CollectionFolders`), `UserDataChanged` (`UserId`, `UserDataList` mit vollständigen `UserItemDataDto`), `ForceKeepAlive`, `KeepAlive`, `Play`, `Playstate`, `GeneralCommand`, `ServerRestarting`, `ServerShuttingDown`. Sitzungen eines verlorenen Websockets werden geschlossen (PR #17079). | nach jedem Reconnect Capabilities neu melden (`POST /Sessions/Capabilities/Full`) |
| Musik | `/Artists` und `/Artists/AlbumArtists` sind veraltet, aber noch da | `/Items?includeItemTypes=MusicArtist` statt `/Artists`. JK nutzt heute `/Artists` (`downloader.py:210`). |
| Plugins | .NET 10; alle Fremd-Plugins müssen neu gebaut werden | Kodi Sync Queue: letzte Version v16 (8. Sept.), „Update to latest Jellyfin preview packages“. Ob sie unter 12 läuft, ist nicht belegt. Jellybear braucht sie nicht (4.1). |
| API-Regel | „If an endpoint isn't listed in the OpenAPI specification it should not be used by clients.“ HLS-Controller sind aus der Spezifikation genommen. | Nur Endpunkte aus der OpenAPI nutzen. Transkodier-URLs nimmt Jellybear unverändert aus `TranscodingUrl`. |

Die Forks nutzen schon `ApiKey` (JK `helper/playutils.py:320-328`, `745`) und den `MediaBrowser`-Header (JC `jellyfin.py:342`). Upstream hat das mit jellyfin-kodi #1091 erledigt.

**Was „nur 12.x“ wegfallen lässt oder vereinfacht:**

- Keine Versionszweige, keine Feature-Erkennung pro Server. Ein Client-Modell gegen eine OpenAPI.
- Kein Kodi-Sync-Queue-Plugin: keine Erkennung, kein Fallback, keine Option, keine Anleitung zur Plugin-Installation.
- Segmente ohne 404-Fallback und ohne Intro-Skipper-Sonderwege.
- Quick Connect nur in der POST-Form.
- Keine `/emby`-Pfade. Damit entfällt auch die Migration „#162“ (JK `database/__init__.py:69-82`).
- Nur ein Auth-Weg: Header für Abfragen, `ApiKey` für Kodi-URLs.
- Fortsetzposition nur aus `UserData`; Gesehen-Status gilt versionsübergreifend.
- Testmatrix: Kodi 21 und 22 × ein Jellyfin 12 (jeweils das neueste 12.x).

**Ältere Server erkennen:**

1. Vor dem Anmelden `GET /System/Info/Public` abfragen (ohne Auth). Daraus kommen `Version`, `ProductName`, `Id` und `ServerName`.
2. Bei `ProductName` ≠ „Jellyfin Server“ oder einer Hauptversion < 12 kein Login-Dialog. Stattdessen ein OK-Dialog:
   > **Jellyfin 12 nötig**
   > ‹ServerName› läuft mit Jellyfin 10.11.11. Jellybear braucht Jellyfin 12 oder neuer.
   > Bitte aktualisiere den Server und verbinde dich dann erneut.
3. Ein Server aus der LAN-Suche, der zu alt ist, steht ausgegraut in der Liste („Jellyfin 10.11 – zu alt“).
4. Beim Start des Service dieselbe Prüfung je Verbindung. Ist ein Server zurückgestuft, wird die Verbindung pausiert, und eine Meldung erscheint einmal. Die Bibliothek bleibt stehen und wird nicht gelöscht.
5. Bei einem neuen 12.x sind 404 oder unbekannte Felder Fehler im Log. Das Add-on läuft dabei weiter: unbekannte Felder werden ignoriert und fehlende als leer behandelt.

### 3.12 Koexistenz mit anderen Quellen

**Anforderung (Owner, 2026-11-29):** In derselben Kodi-Bibliothek können auch Einträge anderer Quellen liegen: PlexKodiConnect, jellyfin-kodi während des Umstiegs, lokale Quellen aus Kodis eigenem Scan. Jellybear arbeitet daneben, ohne sie zu stören.

**Was JK und PKC heute tun, das Koexistenz bricht:**

| Add-on | Was | Stelle | Folge für Fremdzeilen |
|---|---|---|---|
| JK | „Lokale DB zurücksetzen“ leert jede Tabelle der Video- und Musik-DB außer `version`/`videoversiontype` | `database/__init__.py:263-290` (`reset_kodi`) | löscht PKC-, Jellybear- und lokale Einträge |
| JK | Omega-Migration bei jedem Start: legt für **jeden** Film ohne Videoversion eine an, danach `UpdateLibrary(video)` und `ReloadSkin()` | `objects/kodi/movies.py:144-180`, `queries.py:844-851`, `library.py:137-143` | schreibt in fremde Filme |
| JK | Musik-Künstler per Name übernommen (`COLLATE NOCASE`), dann umbenannt, aktualisiert und beim Entfernen gelöscht | `objects/kodi/music.py:50-90`, `281`; `queries_music.py:25-30` | ändert oder löscht Künstler eines lokalen Scans oder von PKC |
| JK | Pfadzeilen per `strPath` wiederverwendet; im Pfadmodus beim Entfernen gelöscht | `objects/kodi/kodi.py:60-75`, `objects/musicvideos.py:313-314` | löscht fremde Pfade (nur im Pfadmodus) |
| JK | IDs per `max(id)+1` außerhalb einer Schreibsperre, teils `INSERT OR REPLACE` | `objects/kodi/queries.py:7-55`, `546` | Kollision mit einem parallel schreibenden PKC; `OR REPLACE` überschreibt dann dessen Zeile |
| JK | `UpdateLibrary(video)` nach Syncs | `library.py:286-296` | scannt lokale Quellen ungefragt |
| JK | WAL auf Kodis DBs erzwungen | `database/__init__.py:57-60` | greift in Kodis Journal ein |
| PKC | Erste Einrichtung leert Video-, Musik- und Texture-DB und löscht `special://thumbnails/` | `initialsetup.py:612-640`, `utils.py:463-500`, `kodi_db/__init__.py:60-105`, `kodi_db/common.py:159-169` | löscht alles, auch Jellybear |
| PKC | Bei veralteter eigener DB-Version Reset und damit dasselbe Wipe; ohne Rückfrage, wenn ausgelöst | `sync.py:199-217` | dito |
| PKC | IDs per `MAX+1`, mit eigener Schreibsperre nur gegen sich selbst | `kodi_db/video.py` (laut Fork-Notiz bewusst beibehalten) | Kollision mit Jellybear, wenn beide gleichzeitig schreiben |
| PKC | löscht leere Sets und verwaiste Personen samt Bild | `kodi_db/video.py:827-835`, `446-462` | bei geteilten Sets/Personen harmlos, solange die Waisen-Prüfung über alle Links geht. Das tut sie. |
| PKC | räumt nur `files` mit eigenem Plugin-Präfix auf | `kodi_db/video.py:155-166` | gutes Vorbild |

**Regeln für Jellybear:**

1. **Eigene Zeilen:** Jellybear ändert und löscht nur Zeilen, die in seiner Mapping-Tabelle stehen. Das sind Medien (`movie`, `tvshow`, `seasons`, `episode`, `musicvideo`, `album`, `song`), deren `files`, `path`, `bookmark`, `streamdetails`, `uniqueid`, `rating`, `art` und die Links dieser Medien.
2. **Eigene Pfade:** nur `plugin://plugin.video.jellybear/…`. Keine fremde Pfadzeile wird wiederverwendet.
3. **Geteilte Nachschlagezeilen** (`actor`, `genre`, `studio`, `country`, `tag`, `sets`; Musik: `artist`, `genre`):
   - per Name wiederverwenden, wie Kodi selbst;
   - in der Mapping-Tabelle vermerken, ob Jellybear die Zeile angelegt hat;
   - nur löschen, wenn Jellybear sie angelegt hat **und** kein Link mehr auf sie zeigt, egal von wem;
   - fremde Zeilen nie umbenennen und nie ihre Bilder oder Biografien überschreiben. Bei Musik-Künstlern ist das die häufigste Falle.
4. **IDs:** `INSERT` ohne ID, dann `cursor.lastrowid`. Schreiben in `BEGIN IMMEDIATE`, kurze Transaktionen, Retry bei `SQLITE_BUSY`. Kein `INSERT OR REPLACE` auf geteilten Tabellen.
5. **Keine globalen Eingriffe:**
   - kein `DELETE` ohne Bezug auf eigene IDs;
   - keine „für alle Filme“-Migrationen;
   - kein `VACUUM`;
   - kein Umschalten des Journals;
   - kein `UpdateLibrary` ohne Pfad;
   - kein Leeren der Texture-DB. Gelöscht werden nur Texturen der eigenen Bild-URLs.
6. **„Bibliothek neu aufbauen“** löscht nur die eigenen Zeilen über das Mapping, je Verbindung oder Bibliothek, und synchronisiert neu. Es gibt keinen Reset der ganzen Kodi-DB, auch nicht unter Erweitert.
7. **Schema-Version:** Jellybear prüft beim Start die nötigen Tabellen und Spalten der Kodi-DB, nicht die genaue Versionsnummer. Passen sie nicht (z. B. neueres Kodi), schreibt Jellybear nicht, pausiert den Sync und meldet „Diese Kodi-Version kennt Jellybear noch nicht“. Es löscht und migriert nichts.
8. **Fremde Ereignisse ignorieren:** `VideoLibrary.OnUpdate`/`OnRemove` für IDs außerhalb des Mappings meldet Jellybear nicht an Jellyfin. Der Player-Monitor reagiert nur auf Wiedergabe eigener Plugin-Pfade, wie Fork `fcc0f2d7`.
9. **Segmente:** Beim Start eines eigenen Items setzt Jellybear die `segments.*`-Properties und räumt sie danach. Spielt ein fremdes Item, rührt es sie nicht an; PKC setzt dann `segments.provider` selbst.
10. **Drift-Prüfung:** Der Abgleich zwischen Add-on-DB und Kodi-DB (4.7) betrachtet nur eigene Zeilen. Entfernt Kodis „Bibliothek bereinigen“ eigene Einträge, holt Jellybear sie still zurück.
11. **Hinweis bei der Einrichtung:** Sind `plugin.video.plexkodiconnect` oder `plugin.video.jellyfin` installiert, kommt einmal ein Hinweis: „PlexKodiConnect bzw. Jellyfin für Kodi löscht bei seinem Zurücksetzen die ganze Kodi-Bibliothek, auch die Titel von Jellybear. Jellybear holt sie danach von selbst zurück.“ Die Drift-Prüfung beim Start erkennt das leere Mapping-Ziel und synchronisiert neu.

**Umstieg von jellyfin-kodi:** Während beide installiert sind, erscheinen die Titel doppelt (JK-Zeilen mit `plugin://plugin.video.jellyfin/…`). Jellybear löscht sie nicht selbst. Das Aufräumen der JK-Zeilen ist ein eigener, ausdrücklicher Schritt in Schritt 4. Er läuft über das Mapping von JK (`jellyfin.db`), nicht über einen Wipe.

**Tests:** Die DB-Adapter-Tests laufen gegen eine Kodi-DB, die schon lokale und PKC-artige Zeilen enthält. Dazu gehören ein Künstler gleichen Namens, ein Set gleichen Namens und ein Film ohne Videoversion. Nach Sync, Update, Entfernen und „Neu aufbauen“ müssen diese Fremdzeilen unverändert sein.

---

## 4. Smarter Sync

Ziel: Volle Syncs und große Änderungen laufen schnell. Kleine Änderungen kommen jederzeit von selbst an und stören weder Wiedergabe noch Oberfläche.

### 4.1 Ereignisquellen

| Quelle | Wann | Liefert | Grenzen |
|---|---|---|---|
| Websocket `LibraryChanged` | live, Sekunden nach dem Server-Ereignis. Der Server bündelt selbst. | IDs: hinzugefügt, geändert, entfernt; betroffene Ordner und Bibliotheken | Nur IDs, die Daten müssen nachgeladen werden. Nichts, solange die Verbindung weg ist. |
| Websocket `UserDataChanged` | live | vollständige UserData je Item: gesehen, Zähler, Position, Favorit, zuletzt gesehen | sofort anwendbar, ohne HTTP |
| Websocket `ServerRestarting`/`ServerShuttingDown` | live | Ankündigung | danach Reconnect und Nachholen |
| `/Items?minDateLastSaved=` je Bibliothek | beim Nachholen | geänderte und neue Items | keine Löschungen |
| `/Items?minDateLastSavedForUser=` | beim Nachholen | geänderte UserData | keine Löschungen |
| Zählabgleich (`limit=0`, `enableTotalRecordCount=true`) | beim Nachholen, im Leerlauf | Anzahl pro Bibliothek und Typ | erkennt Drift, nicht welche Items |
| ID/Etag-Liste (`fields=Etag`, keine Bilder, keine UserData) | wenn der Zählabgleich abweicht, sonst einmal täglich im Leerlauf | Löschungen und alles Verpasste | ~0,5 MB bei 10 000 Items |
| Kodi Sync Queue | – | – | Drop: Server-Plugin; unter 12 nicht belegt (3.11). Die Kombination oben deckt dasselbe ab. |

### 4.2 Nachholen

Auslöser:

- Start des Service;
- Reconnect des Websockets;
- Aufwachen aus Standby (`xbmc.Monitor.onNotification`: `System.OnWake`);
- alle 15 min als Netz, aber nur im Leerlauf.

Ablauf je (Verbindung, Bibliothek):

1. `minDateLastSaved = Wasserstand − 5 min` (Serverzeit, wie PKC `UPDATED_AT_SAFETY`). Geänderte Items laden und in die Schreibwarteschlange legen.
2. `minDateLastSavedForUser` ebenso, nur UserData.
3. Zählabgleich. Bei Abweichung die ID/Etag-Liste laden, Überzähliges entfernen, Fehlendes nachladen.
4. Der Wasserstand rückt nur vor, wenn alle Schritte durchliefen. Item-Fehler halten ihn nicht auf; sie landen in der Fehlerliste (3.2).

Serverzeit: aus dem HTTP-Header `Date` der letzten Antwort. Die Kodi-Uhr ist auf Boxen nach dem Aufwachen oft falsch.

Websocket-Verbindung:

- `wss://…/socket?ApiKey=…&deviceId=…`.
- Bei `ForceKeepAlive` mit Timeout *t* alle *t*/2 ein `KeepAlive` senden.
- Reconnect mit Backoff 1, 2, 5, 10, 30 s, danach alle 60 s.
- Nach dem Reconnect Capabilities melden, dann nachholen.
- Während der Websocket fehlt, alle 2 min ein leichtes Nachholen (Schritte 1–2). So kommen Änderungen auch ohne Websocket nach spätestens 2 min an, wie bei PKC.

### 4.3 Bündeln und Zusammenfassen

- Alle Ereignisse gehen in eine Warteschlange je Verbindung, als Schlüssel (Item-ID, Art).
- Pro Item zählt nur der letzte Stand. `entfernt` schlägt `geändert`, `geändert` schlägt `UserData`.
- Entprellen: losschreiben, wenn 2 s lang nichts Neues kam, spätestens nach 10 s.
- Geänderte Items werden in einem Rutsch geladen: `/Items?ids=…` mit bis zu 100 IDs pro Abfrage und den Sync-`fields`.
- Fehlen Eltern (neue Episode einer unbekannten Serie oder Staffel), werden sie in denselben Batch geladen.
- Ein Batch ist eine Transaktion mit `SAVEPOINT` je Item. Danach folgt ein Kodi-Signal (4.6).
- Große Stöße (Server-Scan, über 200 IDs) wechseln in den Seitenmodus des vollen Syncs, mit Fortschrittsbalken (4.8).

### 4.4 Rücksicht während der Wiedergabe

| Während Video läuft | Verhalten |
|---|---|
| UserData anderer Items | sofort schreiben: billig, ohne Refresh-Signal. Das Signal folgt nach dem Stopp. |
| UserData des laufenden Items von einem anderen Client | ignorieren; der eigene Stopp-Report gewinnt |
| Metadaten, neue Items, Löschungen | sammeln, nicht schreiben. Die Warteschlange läuft 5 s nach dem Stopp los. |
| Löschung des laufenden Items | erst nach dem Stopp |
| Großer Stoß oder erster Sync | pausieren; nach dem Stopp fortsetzen |
| Bilder umschreiben, Konsistenzprüfung | nie während Wiedergabe |

Bei Musik wird geschrieben, aber ohne Widget-Signal, solange die Musik-Bibliothek nicht sichtbar ist. Grund: Musik läuft oft stundenlang im Hintergrund.

Kein `Container.Refresh` und kein Dialog, solange ein Video läuft oder ein modaler Dialog offen ist.

### 4.5 Arbeit im Leerlauf

Leerlauf heißt:

- kein Player aktiv;
- `System.IdleTime(120)`, oder der Bildschirmschoner läuft (`onScreensaverActivated`).

Dann laufen, in dieser Reihenfolge und jederzeit abbrechbar:

1. Fehlerliste erneut versuchen.
2. Zählabgleich aller Bibliotheken.
3. Täglich: ID/Etag-Abgleich einer Bibliothek pro Leerlaufphase, reihum.
4. Bild-URLs umschreiben, wenn sich die GUI-Auflösung geändert hat.
5. Aufräumen: Waisen in der Add-on-DB, alte Fehler.

Jeder Schritt prüft nach jedem Batch, ob noch Leerlauf ist. Ein Tastendruck beendet die Leerlaufarbeit beim nächsten Batch, also innerhalb von etwa einer Sekunde.

### 4.6 Kodi Bescheid geben, ohne Scan

So reagiert Kodi 21 (Quelle `/workspaces/xbmc`):

- Widgets mit Inhalt (`CDirectoryProvider`) laden neu bei jedem `VideoLibrary`/`AudioLibrary`-Ereignis `OnUpdate`, `OnRemove`, `OnScanFinished`, `OnCleanFinished` oder `OnRefresh` (`xbmc/guilib/listproviders/DirectoryProvider.cpp:287-330`).
- Das Home-Fenster aktualisiert seine Summen bei `OnUpdate` mit `playcount` und alles bei den anderen Ereignissen (`xbmc/windows/GUIWindowHome.cpp:74-110`).
- Direkte SQL-Schreibzugriffe lösen kein Ereignis aus.
- JSON-RPC `VideoLibrary.Set*Details` frischt das Item im aktiven Fenster auf (`GUI_MSG_UPDATE_ITEM`, `xbmc/interfaces/json-rpc/JSONRPC.cpp:375-400`). `OnUpdate` meldet es nur, wenn sich `playcount` oder `lastplayed` ändert (`VideoLibrary.cpp:632-637`, `VideoDatabase.cpp:6660-6675`). Ein Aufruf mit unveränderten Werten ist also kein Signal.
- `VideoLibrary.Scan` mit einem `directory`, das es nicht gibt, überspringt den Pfad. Kodi meldet trotzdem `OnScanStarted` und `OnScanFinished` (`xbmc/video/VideoInfoScanner.cpp:115-185`). Das ist ein Signal ohne echten Scan.
- `VideoLibrary.Remove*` meldet `OnRemove`.

**Empfehlung:**

| Fall | Weg |
|---|---|
| Einzelne UserData (live) | per JSON-RPC `VideoLibrary.SetMovieDetails`/`SetEpisodeDetails` mit `playcount`, `resume`, `lastplayed`. Kodi schreibt, meldet `OnUpdate`, weil sich der Wert ändert, und lädt Widgets. Bei 1–20 Items schnell genug. |
| Batch aus Metadaten und neuen Items | per SQL. Danach ein Signal: `VideoLibrary.Scan` mit `directory` auf einen nicht vorhandenen Pfad im Add-on-Profil und `showdialogs: false`. Kodi meldet `OnScanFinished`, Widgets und Home laden einmal neu, kein Quellenscan. Läuft schon ein Kodi-Scan, kommt das Signal nach dessen Ende. |
| Einzelne Löschung | per JSON-RPC `VideoLibrary.RemoveMovie`/`RemoveEpisode`. Kodi räumt Verknüpfungen selbst auf und meldet `OnRemove`. Danach die Add-on-DB nachziehen. |
| Große Löschung | per SQL, dann dasselbe Signal |
| Musik | `AudioLibrary.Scan` mit nicht vorhandenem Pfad. Ob `MusicInfoScanner` sich dabei genauso verhält, muss in kodi-dev geprüft werden. |
| Erste Inhalte einer Art (Home ohne Filme bekommt Filme) | Signal plus `NotifyAll(plugin.video.jellybear, library)`. Nightcity baut Home dann neu (`scripts/nightcity.py:376-390`). |

Eigene Echos: Jellybear merkt sich die IDs, die es gerade per JSON-RPC setzt. Das passende `VideoLibrary.OnUpdate` im eigenen Monitor wird verworfen und nicht an den Server gemeldet. Der Fork löst dasselbe heute für die eigene Wiedergabe (`b0721696`, `helper/own_playback.py`).

Andere Dienste sehen das `OnScanFinished` auch. Für Nightcity ist das gewollt (`home_library`). Ob das Signal auf Kodi 22 gleich wirkt, muss in kodi-dev geprüft werden. Ein echter Scan (`UpdateLibrary(video)`) ist nur der letzte Ausweg.

### 4.7 Drift erkennen

| Prüfung | Kosten | Wann |
|---|---|---|
| Anzahl je Bibliothek und Typ, Server gegen Add-on-DB | 1 Abfrage pro Bibliothek und Typ, wenige Bytes | beim Nachholen, im Leerlauf |
| Add-on-DB gegen Kodi-DB (Mapping zeigt auf vorhandene `idMovie`/`idEpisode`) | ein `LEFT JOIN`, lokal | beim Start. Fängt eine von Kodi gelöschte oder bereinigte Bibliothek ab. |
| ID/Etag-Liste gegen gespeicherte Etags | 1 Abfrage pro Bibliothek, ~0,5 MB je 10 000 Items | bei Abweichung, sonst täglich reihum |
| Prüfsumme über (ID, Etag) je Bibliothek in der Add-on-DB | lokal | macht den täglichen Vergleich billig, wenn die Server-Liste gleich ist |

Gefundene Drift wird still repariert, wie ein normales Ereignis. Nur wenn mehr als 10 % einer Bibliothek abweichen, steht ein Hinweis im Add-on-Menü: „Filme: 312 Titel nachgeholt“.

### 4.8 Fortschritt unaufdringlich zeigen

| Lage | Anzeige |
|---|---|
| Erster Sync | `DialogProgressBG` (Balken oben), Text „Filme: 1 200 von 3 400“. Die Bibliothek füllt sich dabei sichtbar. |
| Großer Stoß (> 200 Items) | derselbe Balken, nur außerhalb der Wiedergabe |
| Kleine Änderungen | nichts |
| Fehler einzelner Items | nichts sofort. Im Add-on-Menü steht eine Zeile „3 Titel konnten nicht übernommen werden“ mit Details. |
| Server weg | eine Meldung beim Ausfall, eine bei der Rückkehr. Nicht bei jedem Reconnect-Versuch. |
| Für die Skin | Home-Properties `jellybear.sync.state` (`idle`, `catchup`, `sync`, `paused`, `offline`) und `jellybear.sync.progress` (0–100). Eine Skin kann ein kleines Symbol zeigen. Nightcity braucht das nicht sofort. |

Nie ein modaler Dialog aus dem Service, außer bei der ersten Einrichtung.

### 4.9 Empfohlenes Design

```
Websocket ──┐                      ┌── Writer (1 Thread je Kodi-DB)
Nachholen ──┼─> Ereignis-Puffer ──>│   SQL-Batch mit SAVEPOINT je Item
Leerlauf  ──┘   pro Verbindung     │   oder JSON-RPC für Einzelfälle
                entprellt 2–10 s   └──> Kodi-Signal (1 × pro Batch)
                zusammengefasst         + Echo-Liste
                    ^
             Gate: Wiedergabe? Dialog? Leerlauf?
```

- Der Puffer kennt nur Item-IDs und Arten. Das Laden passiert im Fetcher, 2 Threads je Verbindung, gedrosselt während Wiedergabe.
- Ein Writer je Kodi-DB, damit nie zwei Transaktionen konkurrieren.
- Das Gate ist eine reine Funktion aus dem Kodi-Zustand. Sie ist ohne Kodi testbar, ebenso Puffer, Zusammenfassen und Wasserstände.
- Keine Window-Properties als interne Kommunikation, nur für die Skin.

**Schon in v0.1:**

- Websocket (`LibraryChanged`, `UserDataChanged`, KeepAlive, Reconnect mit Backoff);
- Nachholen beim Start, beim Reconnect und nach `System.OnWake` mit `minDateLastSaved`/`minDateLastSavedForUser`;
- Zählabgleich und ID/Etag-Liste für Löschungen;
- Puffer mit Entprellen und Zusammenfassen;
- Pause von Metadaten-Schreibzugriffen während Video;
- Kodi-Signal ohne Quellenscan (`Set*Details` für UserData, Leer-Scan nach Batches), mit Echo-Liste;
- Fortschrittsbalken nur beim ersten Sync und bei großen Stößen.

**Später:**

- Leerlauf-Arbeit über den Zählabgleich hinaus (tägliche ID/Etag-Runde, Bilder umschreiben);
- Skin-Properties für den Sync-Zustand;
- die Zeile mit der Fehlerliste im Menü. In v0.1 stehen Fehler nur im Log.

---

## 5. Architektur-Skizze

```
             +-------------------- Domäne (reines Python) --------------------+
             | Connection, Library, Item (Movie/Show/Season/Episode/...),     |
             | UserData, Segment, Chapter, SyncPlan, PlaybackSession          |
             | Regeln: Bibliothekswahl, eigene Zeilen, Etag-Abgleich,         |
             | Wasserstände, Fehlerliste, Reporting-Zustandsautomat,          |
             | Segment-Entscheidung (Knopf/Skip/Nichts)                       |
             +--------------------------------+-------------------------------+
                                              | Ports (Interfaces)
  +---------------+---------------+-----------+---+---------------+--------------+
  | MediaServer   | LibraryStore  | MappingStore  | PlayerPort    | SettingsPort | UiPort
  | (Jellyfin)    | (Kodi-DB)     | (jellybear.db)| (Player/Mon.) | SecretsPort  | (Dialoge, Notify,
  |               |               |               |               |              |  Skin-Properties)
  +-------+-------+-------+-------+-------+-------+-------+-------+------+-------+
          |               |               |               |              |
  JellyfinHttp     KodiVideoDb21/22     SQLite        KodiPlayer     KodiSettings   KodiUi
  JellyfinWs       KodiMusicDb21/22                  KodiMonitor    FileSecrets    SkinContract
```

**Anwendungsdienste** (verbinden Domäne und Ports):

- `SyncService`: erster Sync, Nachholen, Live-Ereignisse. Eine Schreibwarteschlange pro Kodi-DB.
- `PlaybackService`: Pfad auflösen, PlaybackInfo, Reporting, Resume.
- `SegmentService`: Segmente laden, Skin-Vertrag, Auto-Skip.
- `ConnectionService`: Anmelden, Token erneuern, Server finden.

**Prozesse:**

- `service.py` hält alles am Laufen.
- `default.py` (Plugin) ist dünn. Für Wiedergabe und Listen fragt es den Service. Ohne laufenden Service fällt es auf einen direkten HTTP-Aufruf zurück.
- Kanal zwischen beiden: lokaler Socket oder Home-Window-Property mit Ticket.

**Ohne Kodi testbar:**

- die ganze Domäne;
- der Jellyfin-Adapter (gegen aufgezeichnete JSON-Antworten);
- der Kodi-DB-Adapter gegen echte, leere Kodi-21- und Kodi-22-DB-Dateien aus kodi-dev mit `sqlite3`;
- der Reporting-Automat (Ereignisfolgen rein, HTTP-Aufrufe raus);
- die Segment-Logik.

**Nur in Kodi (kodi-dev) testbar:**

- Player-Callbacks;
- Dialoge;
- Widgets-Refresh;
- echte Wiedergabe.

**Maß:**

- Hexagonal nur an den Rändern, die wirklich wechseln oder gemockt werden müssen. Das sind Server, Kodi-DB-Version, Player und UI.
- Keine DI-Frameworks.
- Keine Interfaces für Dinge mit genau einer Implementierung und ohne Testbedarf.

---

## 6. Von null anfangen?

### 6.1 Was im Legacy wirklich stört

**jellyfin-kodi:**

| Problem | Stelle | Warum es stört |
|---|---|---|
| Nur ein Server synchronisiert | `connect.py:57-82`, `entrypoint/default.py:220`, `library.py:516` | Multi-Connection ist Pflicht; der Umbau berührt fast jede Datei. |
| Globaler Zustand über Window-Properties | `helper/wrapper.py` `stop()` liest `jellyfin_should_stop`, `jellyfin_online` pro Item; `views.py:744-990` | Schwer testbar, Rennen beim Neustart |
| Ein Item-Fehler stoppt die Bibliothek | `full_sync.py:291-311`, `361-382` | Verstößt gegen die Vorgabe. |
| Ancestors-Abfrage pro Item bei Live-Updates | `helper/utils.py:569-578`, aufgerufen in `objects/movies.py:75`, `tvshows.py:89/410/601`, `music.py:82/169/306` | Ein HTTP-Aufruf pro Item |
| `max(id)` statt `lastrowid` | `objects/kodi/queries.py:7-55`, `queries_music.py:2-14` | Extra-Abfragen, Rennen mit Kodi |
| Migration „#162“ bei jedem Öffnen der Musik-DB, SQL per `format` | `database/__init__.py:69-82` | LIKE-Scan bei jedem Öffnen, unsauberes SQL |
| DB-Erkennung per `UpdateLibrary(video)`, WAL erzwungen | `database/__init__.py:57-60`, `105-138` | Löst Scans aus, greift in Kodis Journal ein |
| `UpdateLibrary(video)` als Widget-Trigger | `library.py:286-296` | Echter Scan aller Quellen |
| Modale Dialoge im Sync-Thread | `helper/utils.py:210-228` (`validate`), `library.py:557-568` (Ja/Nein-Dialog bei großen Updates) | Blockiert den Sync, wenn niemand vor dem Fernseher sitzt |
| Große Dateien mit vermischten Aufgaben | `entrypoint/default.py` 1404 Zeilen, `objects/actions.py` 1158, `library.py` 1100, `views.py` 1086 | schwer zu ändern |
| 878 Zeilen Settings, viele Corner Cases | `resources/settings.xml` | Usability |

**JellyCon:**

| Problem | Stelle | Warum es stört |
|---|---|---|
| Keine Bibliothek, nur Plugin-Listen | Architektur | Sync ist der Hauptfall. |
| Python-2-Erbe (`six`, `cPickle`) | `datamanager.py:14`, `image_server.py:16` | toter Ballast |
| Riesige Funktionen | `play_utils.py` 1800 Zeilen, `menu_functions.py` 1439, `functions.py` `show_menu` ab `:394` | schwer zu ändern |
| Pickle-Cache auf Platte plus Prüf-Thread | `datamanager.py:52-300` | komplex, Quelle des Double-Back-Absturzes, zusammen mit dem Kodi-Race in `CPythonInvoker::stop()` |
| Lokaler HTTP-Server für Collagen | `image_server.py` | Aufwand ohne Kern-Nutzen |
| 1179 Zeilen Settings | `resources/settings.xml` | Usability |

### 6.2 Was solide ist und teuer neu zu lernen wäre

| Teil | Stelle | Wert |
|---|---|---|
| SQL für MyVideos131 | `objects/kodi/queries.py` (855 Zeilen), `objects/kodi/kodi.py`, `movies.py`, `tvshows.py` | Jede Tabelle: `path`, `files`, `uniqueid`, `rating`, `art`, `actor_link`, `bookmark`, `sets`, `seasons`, `videoversion`, `streamdetails`. Jahre an Fehlerkorrekturen stecken darin. |
| SQL und Regeln für MyMusic83 | `objects/kodi/queries_music.py`, `objects/kodi/music.py`, `objects/music.py` | `album_artist`, `song_artist` mit Rollen, Diskografie (`3e3130d0`), Pfade der Musik-DB, Musikvideo-Künstler (`6d4ab202`). Hier liegen die meisten Fallen. |
| Feldzuordnung Jellyfin → Kodi | `objects/obj_map.json` (369 Zeilen) | deklarativ, direkt übernehmbar |
| Update-Sync nur für Geändertes | `full_sync.py:400-424`, Checksummen in `objects/utils.py` | gemessen: kaum Schreiblast ohne Änderungen |
| Wiedergabe-Reporting mit Randfällen | `player.py` und Fork-Commits aus 3.5, Tests | jeder Fix aus echtem Fehlverhalten |
| Resume-Reset in beide Richtungen | `monitor.py:249`, Fork `a1e3a99d`, `a4aa344e`, `2cb1c0a7`, `tests/test_resume_reset.py` | neu und getestet |
| Segmente und Skin-Vertrag | `player.py:620-940`, `tests/test_media_segments.py`, `test_skin_segments.py` | getestet, Vertrag stabil |
| Anmeldung, Quick Connect, Token-Erneuerung | `jellyfin/connection_manager.py`, `jellyfin/api.py:590-640`, `tests/test_token_renewal.py` | Randfälle beim gesperrten Benutzer |
| Artwork-Breite nach GUI | `helper/api.py:60-130`, `tests/test_api_artwork.py` | schon automatisch |
| Server-Suche per UDP | JC `server_detect.py` | einfach, bewährt |
| Direct-File-Check vor HTTP | JC `play_utils.py:1260-1290` | Vorlage für die Auto-Erkennung |
| Kodi-Profil, Geräteprofil, Untertitel-Download | JK `helper/playutils.py:431-610` | viele Codec-Details |

### 6.3 Wege

| Weg | Was | Erste Testversion | Parität (Sync, Musik, Browse) | Risiko |
|---|---|---|---|---|
| **A. Sauberer Neubau** | leeres Repo, alles neu | ca. 3–4 Wochen | ca. 4–5 Monate | **Hoch.** Musik-DB, Reporting-Randfälle und Kodi-Eigenheiten werden neu gelernt, durch Fehler bei echten Nutzern. |
| **B. Neubau mit gezielter Portierung** | neues Repo und neue Architektur. SQL, Feldzuordnung, Reporting-Regeln, Segment-Logik, Auth-Randfälle werden Stück für Stück übernommen, jeweils mit den Fork-Tests als Spezifikation. | ca. 2–3 Wochen | ca. 2–3 Monate | **Mittel.** Neue Struktur, aber bekannte Regeln. Hauptrisiko: Teile werden übernommen, ohne verstanden zu sein. |
| **C. jellyfin-kodi-Fork umbauen** | im Fork schrittweise: Multi-Connection, Item-Isolation, Settings ausdünnen, Browse aus JC dazu | sofort (Fork läuft) | ca. 3 Monate bis Multi-Connection und Browse | **Mittel bis hoch.** Jeder Schritt berührt globalen Zustand. Upstream-Merges werden unmöglich. Die Architekturziele erreicht man nur halb, und der Fork bleibt in der Zwischenzeit ständig zerlegt. |

Aufwände sind grob und gelten für die bisherige Arbeitsweise (Owner + Agent, kodi-dev).

### 6.4 Empfehlung

**Weg B.** Begründung:

- Die Forks decken heute alles ab. Das Problem ist nicht fehlende Funktion, sondern Struktur: ein Server, globaler Zustand, 200 Optionen. Das lässt sich im Fork nur mit einem Umbau beheben, der so groß ist wie ein Neubau, aber ohne dessen Freiheit.
- Ein reiner Neubau (A) wirft das teuerste Wissen weg: die Kodi-SQL und die Reporting-Randfälle.
- Portieren heißt nicht Code kopieren. Übernommen werden die SQL-Texte, die Feldzuordnung und die Regeln. Die Tests des Forks übersetzt man zuerst; sie müssen grün werden. Den Code dazu schreibt man neu in die neuen Ports.
- Die Forks bleiben bis zur Parität im Wartungsmodus: nur Fixes, keine Features. Jellybear läuft so lange in einem eigenen Kodi-Profil oder in kodi-dev. Zwei Add-ons auf derselben Kodi-DB würden sich gegenseitig die Bibliothek überschreiben.

---

## 7. Erste Testversion und nächste Schritte

### v0.1 – „Filme und Serien, ein Server“

Umfang:

- Eine Verbindung. Server per LAN-Suche oder Adresse. Ein Server älter als Jellyfin 12 wird mit klarer Meldung abgelehnt (3.11). Quick Connect oder Benutzer/Passwort; Passwort merken; Zertifikat prüfen.
- Datenmodell und Pfade schon mit Verbindungs-ID.
- Koexistenz-Regeln aus 3.12 von Anfang an: nur eigene Zeilen, `lastrowid`, kein DB-Reset, Schema-Prüfung, Tests mit Fremdzeilen.
- Bibliotheksauswahl: Filme und Serien, Synchronisieren oder Aus.
- Erster Sync in Seiten, neueste zuerst. Fehler pro Item isoliert, mit Fehlerliste.
- Sets/Sammlungen, Artwork mit Tag und automatischer Breite, Personen, Trailer-Feld.
- Smarter Sync wie in 4.9 beschrieben: Websocket, Nachholen beim Start und nach Standby, Bündeln, Pause während Video, Widget-Refresh ohne Scan.
- Wiedergabe über Plugin-Pfad mit PlaybackInfo: Direct Stream, sonst Server-Transkodierung. Externe Untertitel.
- Reporting Start/Fortschritt/Stopp. Gesehen und Fortsetzen in beide Richtungen sofort. Resume-Reset.
- Segmente über den Skin-Vertrag; Auto-Skip je Typ.
- Einstellungen: nur die 5 Segment-Typen plus „Bibliothek neu aufbauen“.
- Läuft auf Kodi 21. Kodi 22 wird in kodi-dev mitgetestet.

Nicht drin: Musik, Musikvideos, Browse, Playlists, Kontextmenü-Aktionen, Cinema-Modus, Fernsteuerung, eigener Skip-Dialog.

Größe: grob 3 000–4 000 Zeilen plus Tests. Zum Vergleich: JK hat ca. 26 000 Zeilen inklusive Tests.

Messpunkte für den Owner:

- Dauer des ersten Syncs für die eigene Bibliothek;
- Startzeit bis zum Bild;
- Zeit, bis eine Änderung im Jellyfin-Web in Kodi sichtbar ist.

### Schritt 2 – Musik, Musikvideos, mehrere Verbindungen

- Musik-Writer (MyMusic83, Kodi 22 ab 84) mit den Regeln aus JK.
- Musikvideos.
- Mehrere Verbindungen: eine Bibliothek je Server nur einmal wählbar, mehrere Server in dieselbe Kodi-Bibliothek, Duplikate erlaubt (3.7). Dialog „Verbindungen verwalten“.
- Kontextmenü: Favorit, Metadaten aktualisieren.

### Schritt 3 – Browse und Playlists

- Durchsuchen-Modus: die freigegebenen Bibliotheken als Ordnerbaum durchgehen und Titel starten. Plugin-Listen mit Bibliotheks-Properties, wie der JC-Fork (`53425ef`).
- Jellyfin-Playlists (Video und Musik) durchsuchen und abspielen.
- Keine Suche, kein Live-TV, keine Browse-Widgets.
- Höchste Bitrate.
- Kapitel-Erweiterung des Skin-Vertrags.

### Schritt 4 – Umstieg

- Übernahme einer bestehenden jellyfin-kodi-Bibliothek: deren Einträge entfernen, Jellybear-Sync drüber. Gesehen-Status kommt vom Server.
- Cinema-Modus, Fernsteuerung, Extras/Versionen, eigener Skip-Dialog für fremde Skins.
- Danach die Forks einstellen.
