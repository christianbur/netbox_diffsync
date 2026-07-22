# NetBox Sync Engine

Dieses Verzeichnis enthaelt den aktuellen pluginbasierten NetBox-Sync auf Basis einer eigenen DiffSync-orientierten Engine. Diese README ist bewusst als Arbeitsdokument fuer eine andere KI oder einen anderen Entwickler geschrieben, damit Erweiterungen an Quellen, Modellen, Adaptern und dem Writer ohne erneute Exploration moeglich sind.

## Zielbild

Die Engine soll Daten aus modularen Quellen unter `import_ansible/roles/` in ein kanonisches Repository laden, daraus einen Diff gegen NetBox oder gegen einen lokalen Snapshot berechnen und anschliessend gezielt nach NetBox schreiben.

Die Architektur trennt dabei:
- Quellenspezifisches Fetch/Parse
- kanonisches Zwischenmodell
- Manifest und Abhaengigkeiten
- Preload der Zielseite aus NetBox
- Diff/Commit-Plan
- Schreiben nach NetBox

## Aktueller Status

Aktive Quellen:
- `source_microsoft`: Microsoft Service Tags nach `Prefix`
- `source_zscaler`: Zscaler Hub Ranges nach `Prefix`
- `source_hosts_csv`: Beispielquelle fuer `Tenant`, `Device`, `Interface`, `IPAddress`

Aktuell im Writer unterstuetzt:
- `Prefix`
- `IPAddress`
- `Tenant`
- `Device`
- `Interface`

Wichtige funktionale Grenzen:
- `Device` benoetigt aufloesbare Referenzen wie `site`, `role`, `device_type`
- `Interface` benoetigt mindestens ein vorhandenes `Device` und einen `type`
- Snapshot-Preload aus NetBox unterstuetzt aktuell nur `IPAddress`, `Prefix` und `Interface`

## Verzeichnisstruktur

Aktive Bereiche:
- `configs/`: zentrale Laufzeitkonfiguration
- `core/`: eigentliche Sync-Engine
- `core/base/`: Basisklassen fuer kanonische Modelle
- `core/netbox/`: NetBox-Preload und Writer
- `core/repository/`: In-Memory-Repository fuer kanonische Objekte
- `core/schema/`: dynamische Schema-/Object-Type-Abfragen
- `core/state/`: Snapshot-Verwaltung
- `import_ansible/playbooks/`: Ansible-Playbooks
- `import_ansible/tasks/`: Ansible-Orchestrierung des Engine-Laufs
- `import_ansible/group_vars/`: Standardvariablen fuer den Ansible-Lauf
- `import_ansible/inventory.yml`: Standard-Inventory fuer localhost-Lauf
- `import_ansible/roles/`: pluginartige Datenquellen
- `tools/`: direkte CLI-Helfer

## Einstiegspunkte

Ansible:
- `import_ansible/playbooks/site.yml`: Haupt-Playbook fuer den Sync-Lauf
- `import_ansible/tasks/sync_sources.yml`: Hauptorchestrierung, Preflight, Async-Run, Polling, Ergebnis-Debug
- `import_ansible/tasks/sync_engine_poll.yml`: Polling + Logtail fuer laengere Laeufe

Direkter CLI-Runner:
- `tools/run_sync_engine.py`: startet die Engine ohne Ansible-Custom-Module direkt per Python

Engine-Kern:
- `core/engine.py`: Hauptorchestrierung
- `core/config.py`: Laden von globaler Config und Source-Configs
- `core/registry.py`: Discovery von Quellen unter `import_ansible/roles/`
- `core/ansible_source.py`: Ausfuehrung von Source-Roles (Phasen `fetch`/`parse`) ueber `import_ansible/playbooks/run_source_role.yml`
- `core/pipeline.py`: Speichern der geparsten Records in das kanonische Repository
- `core/netbox/model/manifest.py`: Manifest und Reduktion auf relevante Kinds
- `core/netbox/model/dependency.py`: Abhaengigkeitsreihenfolge fuer Kinds
- `core/netbox/adapter/diffsync_adapter.py`: DiffSync-Adapteraufbau
- `core/netbox/snapshot.py`: Preload aus NetBox
- `core/netbox/writer.py`: Schreiben nach NetBox

## Laufmodell

Der aktuelle Lauf ist logisch so aufgebaut:

1. Ansible liest `import_ansible/playbooks/site.yml`
2. `import_ansible/tasks/sync_sources.yml` zeigt Startkontext an
3. Python-Preflight prueft Interpreter und Pakete (`pynetbox`, `diffsync`, `yaml`)
4. Die Engine wird asynchron ueber `tools/run_sync_engine.py` gestartet
5. `import_ansible/tasks/sync_engine_poll.yml` pollt Status und zeigt `engine.log`-Tail an
6. `core/engine.py`:
   - laedt globale Config
   - erzeugt Run-/Log-/Generated-Verzeichnisse
   - entdeckt aktive Quellen
   - reduziert das Manifest auf relevante Kinds plus Abhaengigkeiten
   - fuehrt Quellen aus
   - seedet optional aus dem Snapshot
   - laedt optional Zielobjekte aus NetBox
   - berechnet Diff/Commit-Plan
   - versucht Schreiboperationen
   - schreibt Snapshot und Ergebnisobjekt
7. `import_ansible/tasks/sync_sources.yml` liest die Ergebnisdatei, zeigt Kurzfassung, Hinweise und Details an

## Konfiguration

### `import_ansible/group_vars/all.yml`

Kanonischer Ort:
- `import_ansible/group_vars/all.yml`

Die wichtigsten Standardvariablen sind:
- `sync_engine_dry_run`
- `sync_engine_global_config`
- `sync_engine_sources`

Beispiel:

```yaml
sync_engine_dry_run: false
sync_engine_global_config: "configs/config.yml"
sync_engine_sources:
  - source_microsoft
  - source_zscaler
```

### `configs/config.yml`

Zentrale Konfiguration fuer Engine und NetBox:
- `ansible.python_interpreter`
- `workdir.root`
- `workdir.runtime_dir`
- `workdir.run_dir`
- `workdir.logs_dir`
- `workdir.generated_models_dir`
- `workdir.generated_adapters_dir`
- `logging.level`
- `parallel.workers`
- `netbox.url`
- `netbox.token`
- `netbox.validate_certs`
- `netbox.threading`
- `netbox.strict_filters`
- `sync.create`
- `sync.update`
- `sync.delete`
- `lifecycle.delete_mode`
- `object_types.source_url`
- `object_types.output_file`

Wichtig:
- `netbox.token` darf als `${NETBOX_TOKEN}` gesetzt sein
- `core/config.py` loest das zur Laufzeit gegen die Umgebung auf
- `ansible.python_interpreter: ansible_playbook_python` ist sinnvoll auf Nix, damit derselbe Interpreter wie beim Playbook-Lauf verwendet wird

Artefakte pro Run:
- `core/netbox/model/diffsync_models.json` enthaelt die dynamisch erkannten Manifest-Modelle
- `core/netbox/adapter/pynetbox_adapter_map.json` enthaelt dynamisch aufgeloeste `pynetbox_path`/`rest_api_endpoint` pro Kind

Schema-Quelle fuer Modelle:
- Standard-Kinds kommen aus NetBox OpenAPI `components.schemas` (`/api/schema/`).
- `CustomObject::*` Kinds werden zusaetzlich aus `GET /api/plugins/custom-objects/custom-object-types/` inkl. Feldliste (`fields`) abgeleitet.

## Source-Plugin-Vertrag

Jede Quelle liegt unter `import_ansible/roles/<name>/`.

Pflichtdateien fuer `runtime: ansible`:
- `defaults/main.yml`
- `tasks/main.yml`
- `tasks/fetch.yml`
- `tasks/parse.yml`

Optionale Dateien fuer `runtime: python`:
- `connect_fetch.py`
- `parse.py`

### Minimale `defaults/main.yml`

Pflichtfelder:
- `enabled`
- `tag`

Weitere wichtige Felder:
- `name`
- `runtime`
- `type`
- `provides`
- `managed_fields`
- `required_fields`
- `optional_fields`
- `ignore_unmatched_destination`
- `options`

Beispielhafte Struktur:

```yaml
enabled: true
tag: hosts-csv-ansible
name: Hosts CSV Ansible Example Source
runtime: ansible
type: csv
provides:
  - Tenant
  - Device
  - Interface
  - IPAddress
managed_fields:
  Device:
    - name
    - fqdn
    - tenant
    - site
    - role
    - device_type
    - status
required_fields:
  Device:
    - name
options:
  default_site: "default-site"
```

### Fetch/Parse-Vertrag

`core/ansible_source.py` erwartet folgendes Verhalten:
- `import_ansible/playbooks/run_source_role.yml` inkludiert die Role `{{ source_role_name }}`
- `tasks/main.yml` inkludiert `{{ source_phase }}.yml`
- `tasks/fetch.yml` schreibt Rohdaten nach `raw_file`
- `tasks/parse.yml` schreibt kanonische Datensaetze nach `parsed_file`

Der Parse-Output muss eine JSON-Liste aus Dictionaries sein:

```json
[
  {
    "kind": "Device",
    "key": "router01",
    "attributes": {
      "name": "router01",
      "site": "default-site"
    }
  }
]
```

### Kanonischer Record-Vertrag

Pflichtfelder pro Datensatz:
- `kind`: kanonischer Objekttyp
- `key`: eindeutiger Objekt-Schluessel innerhalb des Kinds
- `attributes`: Mapping der fachlichen Felder

Der Pipeline-Pfad in `core/pipeline.py` macht danach:
- Validierung von `kind`, `key`, `attributes`
- Strict-Check gegen das aktive Manifest (unbekannte `kind` fuehren zu hartem Fehler)
- Pruefung von `required_fields`
- Reduktion auf `managed_fields`
- Speicherung als `CanonicalObject`

## Manifest und Kinds

`core/netbox/model/manifest.py` baut das effektive Manifest dynamisch ueber `pynetbox`
(Object Types + Plugin-Modelle + Custom-Object-Typen).

Es gibt keine statische Default-Objektliste mehr.

Wichtig:
- `reduce_manifest_for_kinds()` reduziert das Gesamtmanifest auf die durch aktive Quellen benoetigten Kinds plus transitive Abhaengigkeiten
- deshalb erzeugen `source_microsoft` und `source_zscaler` aktuell nur ein kleines Manifest um `Prefix`
- `source_hosts_csv` zieht `Tenant`, `Device`, `Interface`, `IPAddress` und deren Abhaengigkeiten nach

## NetBox-Preload

`core/netbox/snapshot.py` laedt Zielobjekte aus NetBox fuer den Vergleich.

Aktuell unterstuetzt:
- `IPAddress`
- `Prefix`
- `Interface`

Wichtige Folge:
- andere Kinds wie `Tenant` und `Device` werden noch nicht aus NetBox vorgeladen
- fuer diese Kinds wird derzeit oft der Snapshot als Vergleichsbasis verwendet
- dadurch koennen Diff-Ergebnisse fuer Einzeltests groesser wirken als erwartet

Fortschrittslogs:
- Preload loggt bei `0, 1000, 2000, ...`
- das wird ueber `engine.log` im Polling angezeigt

## Writer-Vertrag

`core/netbox/writer.py` ist aktuell der wichtigste aktive Integrationspunkt fuer neue Live-Schreibpfade.

Unterstuetzte Kinds:
- `Prefix`
- `IPAddress`
- `Tenant`
- `Device`
- `Interface`

Aktuelles Muster pro Kind:
1. `apply_commit_queue()` waehlt den Kind-spezifischen Handler
2. `_apply_<kind>()` macht Lookup/Create/Update/Tombstone
3. `_..._payload()` baut die NetBox-Payload
4. `_require_lookup()` loest referenzierte Objekte auf und liefert deren ID

Wichtige Grenze:
- das ist noch kein echter generischer Serializer
- die Logik ist weiterhin per Kind verteilt
- unbekannte Kinds werden im Writer hart abgelehnt (kein generischer Fallback)

## `source_hosts_csv`

`source_hosts_csv` ist die aktuelle Beispielquelle fuer Host-naehere Daten.

Dateien:
- `import_ansible/roles/source_hosts_csv/defaults/main.yml`
- `import_ansible/roles/source_hosts_csv/tasks/main.yml`
- `import_ansible/roles/source_hosts_csv/tasks/fetch.yml`
- `import_ansible/roles/source_hosts_csv/tasks/parse.yml`
- `import_ansible/roles/source_hosts_csv/files/hosts.csv`
- `import_ansible/roles/source_hosts_csv/files/interfaces.csv`
- `import_ansible/roles/source_hosts_csv/files/interface_ips.csv`

Die Quelle erzeugt aktuell:
- 2 `Tenant`
- 2 `Device`
- 2 `Interface`
- 2 `IPAddress`

Wichtige Defaults in `defaults/main.yml`:
- `default_tenant`
- `default_interface_name`
- `default_site`
- `default_role`
- `default_device_type`
- `default_device_status`
- `default_interface_type`
- `default_interface_enabled`

Wichtige fachliche Folge:
- fuer Live-Write muessen `default-site`, `default-role`, `default-device-type` oder explizite CSV-Werte in NetBox bereits existieren
- sonst scheitert der Writer mit klaren Referenzfehlern

## Debug und Laufverhalten

`import_ansible/tasks/sync_sources.yml` zeigt vor dem Start:
- effektiven Interpreter
- ausgewaehlte Quellen
- globale Config
- Python-Preflight mit `pynetbox`, `diffsync`, `yaml`

`import_ansible/tasks/sync_engine_poll.yml` macht danach:
- `async_status`
- Tail auf `engine.log`
- Wiederholung im 2-Sekunden-Takt

Wichtig fuer Live-Run:
- wenn `pynetbox` im aktuellen Interpreter fehlt, blockiert der Task den Live-Lauf frueh mit einer klaren Fehlermeldung
- Dry-Run ist weiter moeglich

## Ausfuehrung

Standard-Dry-Run:

```bash
cd /home/christian/homelab/netbox_sync
ansible-playbook -i import_ansible/inventory.yml import_ansible/playbooks/site.yml -e '{"sync_engine_dry_run": true}'
```

Nur eine Quelle testen:

```bash
cd /home/christian/homelab/netbox_sync
ansible-playbook -i import_ansible/inventory.yml import_ansible/playbooks/site.yml -e '{"sync_engine_dry_run": true, "sync_engine_sources": ["source_hosts_csv"]}'
```

Live-Run mit passender Python-Umgebung:

```bash
cd /home/christian/homelab/netbox_sync
export NETBOX_TOKEN='...'
nix-shell -p 'python313.withPackages (ps: with ps; [ pynetbox diffsync pyyaml ansible-core ])' --run "ansible-playbook -i import_ansible/inventory.yml import_ansible/playbooks/site.yml -e '{\"sync_engine_dry_run\": false}'"
```

## Teststrategie

Empfohlene Reihenfolge bei Aenderungen:

1. `python3 -m py_compile` fuer geaenderte Python-Dateien
2. isolierter Dry-Run einer Quelle
3. Dry-Run mit Standardquellen
4. Live-Run nur mit korrekter Python-Umgebung
5. bei neuen Writer-Kinds zuerst Referenzobjekte in NetBox pruefen

Nuetzliche Checks:

```bash
cd /home/christian/homelab/netbox_sync
python3 -m py_compile core/netbox/writer.py tools/run_sync_engine.py
```

```bash
cd /home/christian/homelab/netbox_sync
ansible-playbook -i import_ansible/inventory.yml import_ansible/playbooks/site.yml -e '{"sync_engine_dry_run": true, "sync_engine_sources": ["source_hosts_csv"]}'
```

## Schritt-fuer-Schritt: neue Source anlegen

Diese Anleitung ist der verbindliche Ablauf fuer neue Quellen unter `import_ansible/roles/`.

### 1. Source-Verzeichnis anlegen

Lege ein neues Verzeichnis an:

```bash
cd /home/christian/homelab/netbox_sync
mkdir -p import_ansible/roles/<source-name>/{defaults,tasks,files,meta}
```

Pflichtdateien fuer `runtime: ansible`:
- `import_ansible/roles/<source-name>/defaults/main.yml`
- `import_ansible/roles/<source-name>/tasks/main.yml`
- `import_ansible/roles/<source-name>/tasks/fetch.yml`
- `import_ansible/roles/<source-name>/tasks/parse.yml`

### 2. `defaults/main.yml` sauber definieren

Pflichtfelder:
- `enabled`
- `tag`

Empfohlen fuer neue Sources:
- `name`
- `runtime: ansible`
- `type`
- `provides`
- `fields_by_kind` oder `managed_fields`
- `required_by_kind` oder `required_fields`
- `optional_by_kind` oder `optional_fields`
- `ignore_unmatched_destination`
- `options`

Hinweis zur Kompatibilitaet:
- Die Engine akzeptiert sowohl das neue einfache Schema (`fields_by_kind`, `required_by_kind`, `optional_by_kind`) als auch das alte Schema (`managed_fields`, `required_fields`, `optional_fields`).
- Falls `provides` fehlt, wird es aus den Kind-Maps abgeleitet.

Template fuer neue Sources:

```yaml
enabled: true
tag: my-source-01
name: My Source 01
runtime: ansible
type: json
provides:
  - Prefix
fields_by_kind:
  Prefix:
    - prefix
    - description
    - status
required_by_kind:
  Prefix:
    - prefix
ignore_unmatched_destination: true
options:
  file: files/input.json
  default_status: active
```

### 3. `tasks/main.yml` implementieren

Ziel:
- feste Einstiegspipeline pro Source
- Aufruf von `tasks/fetch.yml` oder `tasks/parse.yml` je nach `source_phase`

Minimales Muster:

```yaml
---
- name: Source phase run
  ansible.builtin.include_tasks: "{{ source_phase }}.yml"
```

### 4. `tasks/fetch.yml` implementieren

Ziel:
- Rohdaten einlesen (Datei, API, Export)
- robust normalisieren
- als JSON nach `raw_file` schreiben

Minimales Muster:

```yaml
---
- name: Source fetch (my-source-01)
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Quelldatei lesen
      ansible.builtin.slurp:
        src: "{{ source_dir }}/{{ source_options.file }}"
      register: raw_blob

    - name: Rohtext normalisieren
      ansible.builtin.set_fact:
        _raw_text: "{{ raw_blob.content | b64decode }}"

    - name: JSON validieren
      ansible.builtin.set_fact:
        _raw_json: "{{ _raw_text | from_json }}"

    - name: Raw JSON schreiben
      ansible.builtin.copy:
        dest: "{{ raw_file }}"
        content: "{{ _raw_json | to_nice_json }}"
      changed_when: false
```

### 5. `tasks/parse.yml` implementieren

Ziel:
- `raw_file` lesen
- Datensaetze auf kanonische Records mappen
- Ergebnis als JSON-Liste nach `parsed_file` schreiben

Der Parse-Output muss immer eine Liste mit Objekten in dieser Form sein:

```json
[
  {
    "kind": "Prefix",
    "key": "10.10.10.0/24",
    "attributes": {
      "prefix": "10.10.10.0/24",
      "description": "My Source",
      "status": "active"
    }
  }
]
```

Minimales Parse-Muster:

```yaml
---
- name: Source parse (my-source-01)
  hosts: localhost
  gather_facts: false
  tasks:
    - name: Raw JSON laden
      ansible.builtin.slurp:
        src: "{{ raw_file }}"
      register: raw_blob

    - name: Rohdaten normalisieren
      ansible.builtin.set_fact:
        _raw_data: "{{ (raw_blob.content | b64decode | from_json) if (raw_blob.content | default('') | length > 0) else {} }}"
        records: []
        _seen: []

    - name: Prefix-Records bauen
      ansible.builtin.set_fact:
        _seen: "{{ _seen + [_pfx] }}"
        records: "{{ records + [ {'kind': 'Prefix', 'key': _pfx, 'attributes': {'prefix': _pfx, 'description': 'My Source: ' ~ _pfx, 'status': 'active'}} ] }}"
      vars:
        _pfx: "{{ item | string | trim }}"
      loop: "{{ _raw_data.prefixes | default([]) }}"
      when:
        - _pfx | length > 0
        - _pfx not in _seen

    - name: Parsed JSON schreiben
      ansible.builtin.copy:
        dest: "{{ parsed_file }}"
        content: "{{ records | to_nice_json }}"
      changed_when: false
```

### 6. Kinds und Felder korrekt waehlen

Pruefe vorab:
- Kind ist im effektiven Manifest vorhanden (oder wird dynamisch entdeckt)
- Pflichtfelder des Kinds sind in `required_*` und in den `attributes` enthalten
- Referenzfelder (z. B. `tenant`, `site`, `role`, `device_type`) existieren in NetBox

Wenn du ein neues Kind live schreiben willst:
- Writer fuer dieses Kind in `core/netbox/writer.py` erweitern
- optional Preload in `core/netbox/snapshot.py` ergaenzen

### 7. Zentraler Lifecycle-Mechanismus (wichtig)

Du musst `import_source` und `import_date` nicht in jeder Source selber setzen.

Zentraler Ablauf:
- Die Engine sammelt Source-Tags am Objekt.
- Beim Schreiben werden `import_source` (mehrere Tags) und `import_date` zentral in `custom_fields` gesetzt.
- Falls die Custom-Fields in NetBox fehlen, werden sie automatisch angelegt bzw. auf fehlende Object Types erweitert, auch fuer Custom Objects.

Das bedeutet:
- Source-Parse nur auf fachliche Felder fokussieren.
- Lifecycle-Felder kommen zentral im Writer.

### 8. Validierung vor dem ersten Lauf

1. Syntax-Check fuer Source-Roles:

```bash
cd /home/christian/homelab/netbox_sync
ansible-playbook --syntax-check import_ansible/playbooks/run_source_role.yml -e '{"source_role_name": "<source-name>", "source_phase": "fetch"}'
ansible-playbook --syntax-check import_ansible/playbooks/run_source_role.yml -e '{"source_role_name": "<source-name>", "source_phase": "parse"}'
```

2. Isolierter Dry-Run nur mit neuer Source:

```bash
cd /home/christian/homelab/netbox_sync
ansible-playbook -i import_ansible/inventory.yml import_ansible/playbooks/site.yml -e '{"sync_engine_dry_run": true, "sync_engine_sources": ["<source-name>"]}'
```

3. Ergebnis pruefen:
- `source_reports.records_parsed` > 0
- keine `missing required fields`-Warnungen
- keine Lookup-Fehler auf Referenzen

### 9. Haeufige Fehler und schnelle Loesungen

- YAML-Fehler in Playbooks:
  - Einrueckung streng auf 2 Spaces pruefen
- Leere Parse-Outputs:
  - `loop`-Quelle und `when`-Bedingungen kontrollieren
- Dict-Key `values` in Ansible:
  - immer Bracket-Zugriff nutzen (`_raw_data['values']`), nicht Dot-Zugriff
- Abhaengige Variablen in `set_fact`:
  - nicht im selben `set_fact` voneinander ableiten, sondern in zwei Schritten
- Referenzfehler im Writer:
  - benoetigte NetBox-Objekte vorab anlegen (z. B. Site, Role, DeviceType)

## Anleitung fuer eine andere KI: neuen Writer-Kind pflegen

1. Verifiziere Endpunkt und Pflichtfelder ueber NetBox OpenAPI und API-Dokumentation
2. Implementiere in `core/netbox/writer.py`:
   - `_apply_<kind>()`
   - `_ <kind>_payload()`
   - Referenzauflosung ueber `_require_lookup()`
3. Falls der Kind fuer Diffs gegen NetBox vorgeladen werden soll, erweitere `core/netbox/snapshot.py`
4. Falls Quellen den Kind liefern, erweitere deren `managed_fields`/`required_fields` passend
5. Teste zuerst per Dry-Run, dann Live mit vorhandenen Referenzobjekten

## Anleitung fuer eine andere KI: generischen Serializer weiterbauen

Das Projekt hat bereits Vorarbeit, aber noch keinen voll generischen Schreibpfad.

Vorhandene Bausteine:
- `core/netbox/model/manifest.py`: kanonische Struktur und Abhaengigkeiten
- `core/netbox/writer.py`: aktuell kind-spezifische Implementierungen

Der naechste sinnvolle Refactoring-Pfad ist:
1. Endpunkt-Resolver auf Basis einer zentralen Mapping-Registry
2. generische Payload-Builder mit per-Kind Override-Hooks
3. generische Referenzauflosung fuer einfache Beziehungen (`tenant`, `site`, `role`, `device_type`)
4. spezielle Sonderfaelle nur noch dort, wo NetBox-Modelle wirklich stark abweichen

## Bekannte Inkonsistenzen und Schulden

Diese Punkte sind bewusst dokumentiert, damit die naechste KI sie nicht erneut entdecken muss:

- `README` beschreibt jetzt den aktuellen Stand; alte QIP-Task-Doku wurde entfernt
- Snapshot-Preload deckt noch nicht alle schreibbaren Kinds ab
- Writer ist funktional gewachsen und noch nicht sauber generisch
- `source_hosts_csv` ist als Beispielquelle nuetzlich, aber die fachlichen Defaults sind nur Platzhalter

## Sollzustand

Wenn eine andere KI dieses Projekt uebernimmt, sollte sie sich an folgenden Leitplanken orientieren:
- neue Quellen immer unter `import_ansible/roles/`
- neue aktive Laufzeitlogik immer unter `core/`
- NetBox-spezifische Schreib-/Preload-Logik unter `core/netbox/`
- einmalige Hilfsskripte unter `tools/`

Das Projekt ist jetzt so strukturiert, dass Erweiterungen moeglich sind, ohne erneut die gesamte Historie oder alte Task-Struktur verstehen zu muessen.
