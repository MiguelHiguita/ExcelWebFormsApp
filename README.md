# ExcelWebFormsApp

Local web application that lets each area of an organization submit its monthly figures through a browser form, which are then written safely into a shared Excel workbook (.xlsm). It includes login, an admin screen for users and an audit log.

Author: Miguel Angel Gonzalez Higuita

## What it does

- Serves per-area web forms (HTML/CSS/JS, no CDN) on `127.0.0.1`.
- Logs users in with a PIN (PBKDF2-SHA256 hash), lockout after repeated failures and session expiry.
- Admin page to create, edit, deactivate, delete users and reset PINs, with a shared `usuarios.json`, a `.bak` copy and an audit log.
- Writes the submitted rows into the workbook tables without breaking formulas, protection or other users' changes.

## How it works

- Backend: Flask served by waitress; Excel written through Microsoft Excel with xlwings (openpyxl engine available for tests without Excel).
- Safe save flow: file lock between users/PCs, structure validation, dated backup, change detection before writing, post-write verification and automatic restore on failure.
- Config in `config/config.ini`; secrets (session secret, sheet password) from environment variables or `config/secretos.ini`.
- `iniciar.pyw` is a windowless launcher that creates a per-user virtualenv, installs `requirements.txt`, starts the server and shuts it down when the browser is closed (heartbeat from the pages).

## Tech stack

Python 3.10+, Flask, waitress, openpyxl, xlwings (Windows + Excel), filelock, vanilla JavaScript.

## Project structure

```
app.py                 Server entry point
iniciar.pyw            Windowless launcher
config/config.example.ini
formulario/            config, seguridad, parametros, servicio, web, iconos
formulario/excel/      libro.py (read/validate), escritura.py (safe write)
formulario/templates/  HTML templates
formulario/static/     CSS and JS
```

## Setup

```
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
copy .env.example .env
copy config\config.example.ini config\config.ini
```

Edit `config/config.ini` (`[excel] ruta`, area sections) and set `SESSION_SECRET` and `SHEET_PASSWORD` in the environment. The workbook must contain the area sheets and the concept tables named in the config, and a `usuarios.json` with at least one user flagged `"admin": true` (`pin_hash` generated with `formulario.seguridad.hash_pin`).

Static images and the font referenced by the templates/CSS are not included; the app falls back to system fonts.

## Usage

```
python app.py
```

Or double-click `iniciar.pyw`. Open `http://127.0.0.1:8501`.

## Note

This is a sanitized portfolio version of an internal automation I built at work. Company names, endpoints, credentials and data were replaced with placeholders, so it will not run against the original systems as-is.
