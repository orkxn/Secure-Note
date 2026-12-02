# Secure Note · Ders Notu Dağıtım Sistemi

[English](#english) · [Türkçe](#türkçe)

---

# English

A web application that distributes lecture notes only to approved users. Every downloaded PDF is
personalised with the recipient's name, student number and a unique download code, so a leaked copy
can be traced back to the download that produced it.

The goal is **deterrence and traceability**. Technically, no system can prevent a file from being
photographed or re-shared (see [Limitations](#limitations)). Architecture and rules: [MIMARI.md](MIMARI.md) (Turkish).

**Contents:** [Features](#features) · [Tech stack](#tech-stack) · [Quick start](#quick-start-docker) ·
[Usage](#usage) · [Configuration](#configuration) · [Deployment](#deployment) ·
[E-mail](#e-mail-notifications) · [Backup and restore](#backup-and-restore) · [Data retention](#data-retention) · [Security](#security) ·
[Limitations](#limitations) · [Development](#development) · [Troubleshooting](#troubleshooting) ·
[Production checklist](#production-checklist) · [License](#license)

## Features

- **Registration with admin approval.** Students register, an administrator approves or blocks them.
  Blocking also ends all open sessions. With e-mail set up, applicants first confirm their address with a
  link (48 hours; sent again when they try to log in); only then can an administrator approve them.
  Applications not confirmed within 7 days are deleted.
- **Note sharing.** Approved students upload notes too (PDF, DOCX, PPTX; 10 per day). Notes are published at once, administrators can deactivate them, and the uploader decides whether their name is shown. Uploaders edit the texts of their notes and take them down or republish them themselves.
- **One course, one group.** Course codes are saved in one spelling ("ceng383", "CENG-383" → `CENG 383`) and grouped by code, so "CENG 383 Data Structures" and "CENG383" are the same course. The note list is searched and paged in the database and can be filtered by course.
- **Document management.** Upload PDF, Word (`.docx`, `.doc`) and PowerPoint (`.pptx`, `.ppt`) files.
  Office files are converted once to a master PDF with LibreOffice. Documents are deactivated, never
  deleted, because download records refer to them.
- **Personalised downloads.** Each download gets a new code (`DL-XXXXX-XXXXX`) and a PDF with a
  visible diagonal mark (name, number, date, code), a footer, hidden copies of the code and document
  metadata. Every page carries its own marks, and hidden copies are mixed into the page's own content,
  so removing the watermark objects does not remove every trace. The personalised file is built in
  memory and never stored. PDF work runs in worker processes, so a long investigation never makes
  downloads wait.
- **Download log and bulk-download warnings.** Administrators see who downloaded what, when, from
  which IP and browser. Users who reach the hourly limit in the last 7 days are flagged.
- **Leak investigation.** Enter a code by hand or upload a leaked PDF, screenshot or photo. The code is
  found even if the metadata was removed, the pages were split, or the edges were cropped. Images and
  pages without text are read with OCR (Tesseract); a misread code is matched to the closest recorded
  codes, and without any code, accounts whose name or number appear in the watermark are suggested.
- **Audit log.** Admin actions, investigations and account security events (lockouts, password and 2FA
  changes) are recorded with time and IP at `/admin/audit`.
- **Automatic retention.** Download records and expired sessions are deleted after 60 days, audit entries
  after 365 days, closed accounts once no download record refers to them (all configurable).
- **Account self-service.** Users change their e-mail and password, set up two-factor authentication and
  close their account. Name and student number are read-only because they appear in the watermark.
- **Course notifications by e-mail.** Users follow courses at `/account/courses` (also courses without
  notes yet) and get one e-mail when notes are published in them. Notes are collected for 10 minutes, so
  several uploads arrive in one message. Mail goes only to addresses confirmed by a link, through an SMTP
  relay; every mail has a one-click unsubscribe link. See [E-mail notifications](#e-mail-notifications).
- **Password reset.** With e-mail set up, "Şifremi unuttum" on the login page mails a one-time link
  (valid 1 hour) to active accounts; the answer is the same for unknown addresses. Without e-mail, or for
  users who cannot read theirs, an administrator creates a one-time link (valid 24 hours) and hands it to
  the user. `python -m app.cli reset-password` covers the last administrator.
- **Two-factor authentication (TOTP).** Optional for students, required for administrators
  (`ADMIN_2FA_REQUIRED`).
- **Privacy notice (KVKK) and source link.** The notice states what is marked and logged. Every page links
  to the source code, as the AGPL requires.

## Tech stack

| Area | Technology |
|---|---|
| Language | Python 3.12 |
| Web framework | FastAPI 0.165, Starlette, Uvicorn 0.54 (ASGI server) |
| Templates and UI | Jinja2 3.1 server-side rendering, plain HTML and CSS. No JavaScript framework, no client-side JavaScript. |
| Database | SQLite via SQLAlchemy 2.1 (written to be portable to PostgreSQL) |
| Migrations | Alembic 1.20 |
| Configuration | pydantic-settings 2.16, `.env` file and environment variables |
| Passwords | argon2-cffi 25.1 (Argon2id) |
| PDF processing and watermarking | PyMuPDF 1.28 (AGPL-3.0), in worker processes |
| OCR (leak investigation) | Tesseract (Turkish + English), in the Docker image |
| Two-factor authentication | TOTP (RFC 6238, built in), QR code with segno 1.6 |
| Office conversion | LibreOffice (headless), in the Docker image |
| Container | Docker, Docker Compose; Debian-based `python:3.12-slim` image |
| Tests | pytest 9.2, FastAPI test client |

Project layout: `app/` (application: routers, models, watermarking, conversion, retention),
`migrations/` (Alembic), `tests/`, `docker-compose.yml`, `Dockerfile`.

## Quick start (Docker)

Requirements: Docker and Docker Compose. LibreOffice is installed inside the image.

1. Copy `.env.example` to `.env`.
2. Generate a `SECRET_KEY` and put it in `.env`:
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
3. Start the service and create the first administrator:
   ```bash
   docker compose up --build -d
   docker compose exec web python -m app.cli create-admin --email admin@example.com --name "Full Name"
   ```
4. Open http://127.0.0.1:8000

The database and uploaded files live in the Docker volume `storage`. Migrations run automatically at
startup.

| Task | Command |
|---|---|
| Follow logs | `docker compose logs -f web` |
| Stop (data is kept) | `docker compose down` |
| **Delete all data** | `docker compose down -v` |

## Usage

1. Students register at `/register` (status: waiting for approval).
2. An administrator approves or blocks them at `/admin/users`.
3. Students and administrators upload notes at `/upload`; students follow, edit and take down their own
   at `/my-notes`. Administrators edit and deactivate notes at `/admin/documents`.
4. Students search on the home page and download personalised PDFs (30 per user per hour).
5. Administrators review `/admin/downloads`, `/admin/investigate` and `/admin/audit`, and create password
   reset links on `/admin/users`. Administrators set up two-factor authentication at their first visit.
6. Everyone can change their e-mail and password, set up two-factor authentication and close their
   account at `/account`.

## Configuration

Read from `.env` or environment variables. After a change, run `docker compose up -d`.

| Variable | Default | Description |
|---|---|---|
| `SECRET_KEY` | (required) | At least 32 random characters. Changing it logs everyone out. |
| `DEBUG` | `false` | Set `true` only for development (enables `/docs`). |
| `DATABASE_URL` | `sqlite:///storage/app.db` | Set by Compose in Docker. |
| `STORAGE_DIR` | `storage` | Uploaded files. Set by Compose in Docker. |
| `MAX_UPLOAD_MB` | `50` | Maximum upload size. |
| `SOFFICE_PATH` | empty | LibreOffice path; found automatically if empty. |
| `CONVERSION_TIMEOUT_SECONDS` | `60` | Conversion time limit. |
| `SESSION_IDLE_MINUTES` | `480` | Session ends after this much inactivity. |
| `SESSION_MAX_DAYS` | `7` | Maximum session lifetime. |
| `COOKIE_SECURE` | `true` | Keep `true` in production. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Trusted proxy addresses (see [Deployment](#deployment)). |
| `CLIENT_IP_HEADER` | empty | Header that carries the visitor's IP, e.g. `CF-Connecting-IP` behind Cloudflare. |
| `KVKK_CONTROLLER_NAME` | placeholder | Data controller named in the privacy notice. |
| `KVKK_CONTACT_EMAIL` | placeholder | Contact address in the privacy notice. |
| `RETENTION_DAYS` | `60` | Days before download records (and backups made by `scripts/backup.sh`) are deleted. |
| `AUDIT_RETENTION_DAYS` | `365` | Days before audit log entries are deleted. |
| `ADMIN_2FA_REQUIRED` | `true` | Administrators must set up two-factor authentication. |
| `PDF_WORKERS` / `PDF_HEAVY_WORKERS` | `2` / `1` | Worker processes for downloads / for uploads and investigations. `0` runs in the web process. |
| `OCR_LANGUAGES` | `tur+eng` | Tesseract languages for the leak investigation. |
| `CONVERTER_SPOOL_DIR` | empty | Shared folder of the converter container. Set by Compose; empty converts in the web process. |
| `BACKUP_AGE_RECIPIENT` | empty | Public `age` key with which `scripts/backup.sh` encrypts backups. |
| `PUBLIC_BASE_URL` | empty | Address of the site, e.g. `https://notlar.example.com`. Links in e-mails point here. |
| `SMTP_HOST` / `SMTP_PORT` | empty / `587` | SMTP relay. E-mail is off until `SMTP_HOST`, `MAIL_FROM` and `PUBLIC_BASE_URL` are set. |
| `SMTP_SECURITY` | `starttls` | `starttls` (port 587), `ssl` (port 465) or `none` (local test server only). |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | empty | Relay login. |
| `MAIL_FROM` | empty | Sender address, e.g. `notify@example.com`. Its domain must be set up at the relay. |
| `NOTIFY_DELAY_MINUTES` | `10` | New notes are collected this long before one e-mail goes out. |
| `MAIL_DAILY_LIMIT` | `250` | E-mails per day (Turkish time). Notifications stop at 80 % and continue the next day; password resets and confirmations use the rest. `0` = no limit. |
| `SOURCE_CODE_URL` | this repository | Source code link in the footer (AGPL). |

## Deployment

The application listens only on `127.0.0.1:8000`. Publish it through an **HTTPS reverse proxy** and do not
expose the port directly.

### Option A: nginx

Example configuration (replace the certificate paths; Let's Encrypt works well). This example has not been
tested on a live server; check it with `nginx -t`:

```nginx
server {
    listen 80;
    server_name notes.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name notes.example.com;
    ssl_certificate     /etc/letsencrypt/live/notes.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/notes.example.com/privkey.pem;

    client_max_body_size 51m;     # MAX_UPLOAD_MB + 1
    proxy_read_timeout 180s;      # Word/PowerPoint conversion time

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        # Overwrite, do not append ($proxy_add_x_forwarded_for): otherwise clients can fake their IP.
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

Add to `.env`:

```
FORWARDED_ALLOW_IPS=*
```

Under Docker, requests reach the application from the Docker network address, so this setting is needed.
`*` is safe only while the port is bound to `127.0.0.1` and the proxy overwrites the forwarding headers.
Without it, download records show the proxy's address, all users share one login limit, and the HSTS header
is not sent.

Check: after going live, download a file from your own connection and confirm your public IP appears in
`/admin/downloads`.

### Option B: Cloudflare Tunnel

Point the tunnel's service at `http://localhost:8000` and add to `.env`:

```
FORWARDED_ALLOW_IPS=*
CLIENT_IP_HEADER=CF-Connecting-IP
```

- `CLIENT_IP_HEADER` is **required**. Cloudflare keeps any `X-Forwarded-For` value the visitor sent and
  appends the real address, so without this setting the IP can be faked and IP-based limits bypassed.
- Keep the `127.0.0.1:8000` binding in `docker-compose.yml`; the two settings above are safe only because the
  port is not reachable from outside.
- Do not enable **Remove visitor IP headers** in Cloudflare. Without the header, IPs are recorded as `unknown`
  and all users share one limit.
- Cloudflare terminates HTTPS, so passwords and file downloads pass through its servers in clear text.
  Reflect this in your privacy notice.

## E-mail notifications

The application hands e-mail to an **SMTP relay** (Brevo, Resend, Amazon SES, Mailgun, a university mail
server...), which delivers it. Running your own mail server (Postfix, Stalwart) on a home connection does
not work: home IP addresses are on block lists and providers close port 25. A relay also signs mail for
your domain, so it does not land in spam. Example with Brevo (free plan: 300 e-mails per day) and a
domain whose DNS is at Cloudflare:

1. Create a Brevo account. Under **Senders, domains & dedicated IPs → Domains**, add your domain (for
   `notify@example.com`: `example.com`).
2. Brevo shows several DNS records (a verification code, DKIM, DMARC). Add each in the Cloudflare
   dashboard under **DNS → Records**. Set CNAME records to **DNS only** (grey cloud), not proxied:
   proxied records break DKIM. Then click **Verify** in Brevo.
3. If the domain has no DMARC record yet, add one (TXT, name `_dmarc`):
   `v=DMARC1; p=none; rua=mailto:<an address you read>`. After a few weeks without problems, change
   `p=none` to `p=quarantine`.
4. Under **SMTP & API → SMTP**, create an SMTP key. Add to `.env`:
   ```
   PUBLIC_BASE_URL=https://notlar.example.com
   SMTP_HOST=smtp-relay.brevo.com
   SMTP_PORT=587
   SMTP_USERNAME=<the SMTP login Brevo shows>
   SMTP_PASSWORD=<the SMTP key>
   MAIL_FROM=notify@example.com
   ```
5. Apply and send a test message:
   ```bash
   docker compose up -d
   docker compose exec web python -m app.cli send-test-mail --to you@example.com
   ```
   In Gmail, **Show original** should report `SPF: PASS`, `DKIM: PASS` and `DMARC: PASS`.

Other relays work the same way: their host, port and login go into `SMTP_*`, their DNS records into
Cloudflare.

**Own mail server (e.g. Stalwart on a VPS).** Create a mailbox for the sender (`notify@example.com`) and
log in with it:

```
SMTP_HOST=mail.example.com
SMTP_PORT=465
SMTP_SECURITY=ssl
SMTP_USERNAME=notify@example.com
SMTP_PASSWORD=<the mailbox password>
MAIL_FROM=notify@example.com
```

For the server to deliver to Gmail and others itself, it needs: outgoing port 25 open (many cloud providers
block it until asked), a reverse DNS (PTR) record for its IP set to its host name (set at the provider, not
in Cloudflare), its DKIM key published in DNS, and the domain's SPF record listing it (e.g.
`v=spf1 mx ~all`). Without these, mail is refused or lands in spam. Alternatively, let the server pass
outgoing mail to a relay (Stalwart: a "relay host" route), which then signs it.

Notes:

- `PUBLIC_BASE_URL` must be a fixed address. A Cloudflare **Quick Tunnel** (`baslat.bat`) gets a new
  `trycloudflare.com` address at every start, so links in e-mails would stop working. Use a named tunnel
  with your own hostname (Cloudflare dashboard: **Zero Trust → Networks → Tunnels**).
- Users confirm their address at `/account/courses` before they get any notification; changing the
  address requires a new confirmation.
- E-mail addresses and note titles pass through the relay. Name it in the privacy notice (it may store
  data outside Turkey; see the KVKK checklist item).
- Replies to `MAIL_FROM` go nowhere unless the domain receives mail. To forward them, enable Cloudflare
  **Email Routing** for the domain.

## Backup and restore

A backup contains the database and the uploaded files. Keep your `.env` separately.

> Backups contain personal data (names, e-mail, student numbers, IP addresses, password hashes). Store
> them encrypted, with restricted access, away from the server.

### Create a backup

`scripts/backup.sh` backs up while the site keeps running: the database is copied with SQLite's backup
API, then the uploaded files are added. With `BACKUP_AGE_RECIPIENT` set it encrypts the archive and the
`.env` copy with [age](https://age-encryption.org); backups older than `RETENTION_DAYS` are deleted, as
the privacy notice promises.

```bash
age-keygen -o backup-key.txt      # once, on your own computer; keep this file OFF the server
# put the printed public key (age1...) into the server's .env as BACKUP_AGE_RECIPIENT=age1...
./scripts/backup.sh
```

Daily with cron (`crontab -e`):

```
30 3 * * * /srv/secure-note/scripts/backup.sh >> $HOME/backups/backup.log 2>&1
```

Copy backups away from the server too, and delete copies older than 60 days there yourself.

### Restore

**Warning:** the second command permanently deletes all current data. Check the backup first, and back up
the current state too if needed.

```bash
age -d -i backup-key.txt storage-2026-01-31-033000.tar.gz.age > restore.tar.gz   # if encrypted
docker compose stop
docker compose down -v
docker compose create web
gunzip -c restore.tar.gz | docker compose cp - web:/app/storage
docker compose run --rm --no-deps --user root web chown -R appuser:appuser /app/storage
docker compose up -d
```

Without the `chown` step the application cannot write to the database. Practise a restore on another machine
a few times a year.

## Data retention

Download records older than `RETENTION_DAYS` are deleted permanently. Expired sessions are removed too.
Deletion runs at startup and every hour. To run it manually:

```bash
docker compose exec web python -m app.cli purge
```

User accounts and documents are never deleted automatically. The application keeps no access log, so IP
addresses do not accumulate. Your reverse proxy's logs do contain IPs: limit their retention to 60 days
too (for example with `logrotate`).

After a download record is deleted, a leaked file carrying its code can no longer be traced to a person.
The visible name and number on the file remain readable.

## Security

- Passwords are hashed with Argon2id and must be 10 to 128 characters.
- Server-side sessions. The cookie is signed, `HttpOnly`, `Secure` and `SameSite=Lax`. The database stores
  only a hash of the session token.
- Two-factor authentication (TOTP, RFC 6238) for every account, required for administrators. Codes cannot
  be reused; 5 wrong codes per 15 minutes per user.
- Every POST request is protected by a CSRF token. Download links opened from other sites are refused
  (`Sec-Fetch-Site` and `Referer` checks).
- Rate limits: 5 failed logins per IP and e-mail in 15 minutes; 50 failed logins per IP in 15 minutes;
  30 registrations per IP per hour; 30 downloads per user per hour; 5 wrong current-password attempts per
  user in 15 minutes on the account page.
- Uploaded files are stored outside the web root under random names and served only through an
  authorised endpoint. Uploads are checked by extension and by content.
- Uploads by students: `.pdf`, `.docx`, `.pptx` only, 10 notes per day, 20 attempts per hour, no duplicate
  files, no previously downloaded copies. Office files that load external content are refused, LibreOffice
  runs with macros and linked content disabled, and scripts, attachments and automatic actions are removed
  from PDFs.
- Request bodies are size-limited (64 KB for forms, `MAX_UPLOAD_MB` for uploads, and uploads only with a
  signed session cookie, so anonymous visitors cannot send large bodies).
- LibreOffice runs in a separate container without network access, without the database, the uploaded
  files or `SECRET_KEY`; it sees only a shared spool folder. Both containers run with a read-only root
  file system, no Linux capabilities, `no-new-privileges` and memory limits.
- SQLite runs in WAL mode with a busy timeout, so readers never wait for writers.
- Response headers ([app/headers.py](app/headers.py)): a strict `Content-Security-Policy` (`default-src 'none'`),
  `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`, `Cross-Origin-Opener-Policy`,
  `Cross-Origin-Resource-Policy`, `Permissions-Policy`, `Strict-Transport-Security` over HTTPS, and
  `Cache-Control: no-store` on pages.
- Server errors return a generic page; details go only to the log.

## Limitations

- Screenshots, photographs and printouts keep only the visible watermark. OCR reads it when it is sharp
  enough; blurred or heavily cropped photos may not be readable.
- Someone familiar with PDF tools can still remove the marks with enough effort.
- Student uploads are not reviewed before publication; administrators must watch for inappropriate or
  copyrighted material.
- Accounts approved before e-mail was set up may have unconfirmed addresses; reset links and notifications
  still go there. Such users confirm their address at `/account/courses`.
- Notification e-mails are sent by the web process, one minute apart at most; with several web
  processes, each would send (the default runs one).
- Very old browsers send neither `Sec-Fetch-Site` nor `Referer`, so cross-site download links cannot be
  distinguished from direct ones.
- IPv6 addresses can change often; the per-IP limits do not fully protect against address rotation.
- Only SQLite has been tested as the database.

## Development

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt

copy .env.example .env            # Linux/macOS: cp .env.example .env
# set SECRET_KEY in .env

alembic upgrade head
python -m app.cli create-admin --email admin@example.com --name "Full Name"
uvicorn app.main:app --reload
```

Run the tests with `pytest` and the linter with `ruff check app tests migrations/env.py`. Without
LibreOffice or Tesseract installed, their tests are skipped. CI (GitHub Actions) runs everything inside the
Docker image, so nothing is skipped there; Dependabot proposes dependency updates weekly.

Try the watermark without the web app (output: `storage/sample/watermarked.pdf`):

```bash
python -m app.cli watermark-sample
python -m app.cli watermark-sample --input lecture.pdf --output result.pdf --name "Full Name" --student-no 123
```

After changing a model:

```bash
alembic revision --autogenerate -m "description"
alembic upgrade head
```

## Updating

Step-by-step checklist and release notes: [docs/GUNCELLEME.md](docs/GUNCELLEME.md) (Turkish).
On the server, one command: `./scripts/update.sh`. It backs up the data volume, pulls the code, rebuilds,
and checks that the app responds. It never deletes data.

## Troubleshooting

| Symptom | Likely cause |
|---|---|
| Container keeps restarting | `SECRET_KEY` missing, too short or still `change-me`. Check `docker compose logs web`. |
| Login succeeds but the login page returns | The site is reached over plain HTTP, so the `Secure` cookie is not sent. Use HTTPS. Set `COOKIE_SECURE=false` only for local development. |
| "Form could not be verified" | The page was open for a long time. Reload it. |
| Word/PowerPoint upload fails | The file is corrupt or password-protected, or conversion timed out. LibreOffice may be missing when running outside Docker. |
| Administrator password lost | `docker compose exec web python -m app.cli reset-password --email admin@example.com` |
| Administrator lost the 2FA phone | `docker compose exec web python -m app.cli disable-2fa --email admin@example.com` |
| Word/PowerPoint upload says the conversion service is not running | `docker compose ps converter` and `docker compose logs converter`. |
| `port is already allocated` | Another program or an old installation uses port 8000. |

---

## Production checklist

- [ ] **License (AGPL):** The `SOURCE_CODE_URL` must be publicly reachable and show the same code as the running version. A private repository makes the link useless.
- [ ] **Privacy notice (KVKK):** The [notice](app/templates/kvkk.html) is a draft. Have a legal expert review the legal basis and the retention of account data. Make sure `KVKK_CONTROLLER_NAME` and `KVKK_CONTACT_EMAIL` are set in the server's `.env`. With e-mail notifications on, name the relay service (a transfer abroad) in the notice.
- [ ] `.env`: a new strong `SECRET_KEY`, `DEBUG=false`, `COOKIE_SECURE=true`.
- [ ] HTTPS reverse proxy is in place, `FORWARDED_ALLOW_IPS` is set and real IPs appear in the logs.
- [ ] Test accounts and documents are removed (starting with a fresh volume is easiest).
- [ ] `BACKUP_AGE_RECIPIENT` is set, `scripts/backup.sh` runs daily from cron, and a restore has been tested at least once.
- [ ] Every administrator has set up two-factor authentication.
- [ ] Security updates for Docker and the Python dependencies are being tracked.

---

## License

Copyright (C) 2026 Orkun Keçeli

This program is free software: you can redistribute it and/or modify it under the terms of the GNU
Affero General Public License as published by the Free Software Foundation, version 3 or (at your
option) any later version. It is distributed without any warranty. Full text: [LICENSE](LICENSE).

PDF processing uses [PyMuPDF](https://github.com/pymupdf/PyMuPDF), which is licensed under AGPL-3.0.

---

# Türkçe

Ders notlarını yalnızca onaylı kullanıcılara sunan web uygulaması. Her indirilen PDF, indiren kişinin
adı, öğrenci numarası ve o indirmeye özel bir kodla kişiselleştirilir; sızan bir kopya bu kodla
indirmeye kadar izlenebilir.

Amaç **caydırmak ve iz sürebilmektir**. Teknik olarak hiçbir sistem bir dosyanın fotoğrafının çekilmesini
ya da yeniden paylaşılmasını engelleyemez (bkz. [Sınırlar](#sınırlar)). Mimari ve kurallar:
[MIMARI.md](MIMARI.md).

**İçindekiler:** [Özellikler](#özellikler) · [Teknoloji yığını](#teknoloji-yığını) ·
[Hızlı kurulum](#hızlı-kurulum-docker) · [Kullanım](#kullanım) · [Ayarlar](#ayarlar) ·
[Deploy](#deploy) · [E-posta](#e-posta-bildirimleri) · [Yedekleme](#yedekleme-ve-geri-yükleme) · [Saklama süresi](#saklama-süresi) ·
[Güvenlik](#güvenlik) · [Sınırlar](#sınırlar) · [Geliştirme](#yerel-geliştirme) ·
[Sorun giderme](#sorun-giderme) · [Yayın öncesi](#yayın-öncesi-kontrol-listesi) · [Lisans](#lisans)

## Özellikler

- **Kayıt ve yönetici onayı.** Öğrenciler kayıt olur, yönetici onaylar veya engeller. Engelleme açık
  oturumları da kapatır. E-posta ayarlıysa başvuran önce adresini bağlantıyla doğrular (48 saat; giriş
  yapmayı denerse yeniden gönderilir); yönetici ancak bundan sonra onaylayabilir. 7 gün içinde
  doğrulanmayan başvurular silinir.
- **Not paylaşımı.** Onaylı öğrenciler de not yükler (PDF, DOCX, PPTX; günde 10). Not hemen yayınlanır, yönetici pasife alabilir, adının görünüp görünmeyeceğine yükleyen karar verir. Yükleyen, notunun bilgilerini düzenleyebilir, notu kendisi yayından kaldırıp yeniden yayınlayabilir.
- **Bir ders, bir grup.** Ders kodları tek yazımla kaydedilir ("ceng383", "CENG-383" → `CENG 383`) ve koda göre gruplanır; "CENG 383 Veri Yapıları" ile "CENG383" aynı derstir. Not listesi veritabanında aranır, sayfalanır ve derse göre süzülebilir.
- **Doküman yönetimi.** PDF, Word (`.docx`, `.doc`) ve PowerPoint (`.pptx`, `.ppt`) yüklenebilir. Ofis
  dosyaları yükleme sırasında LibreOffice ile bir kez PDF'e çevrilir. Dokümanlar silinmez, pasife alınır;
  çünkü indirme kayıtları onlara bağlıdır.
- **Kişiye özel indirme.** Her indirmede yeni bir kod (`DL-XXXXX-XXXXX`) üretilir ve PDF'e görünür çapraz
  filigran (ad, numara, tarih, kod), alt bilgi, gizli kod kopyaları ve üst veri eklenir. Her sayfanın kendi
  işaretleri vardır ve gizli kopyaların bir kısmı sayfanın kendi içeriğine karışır; filigran nesnelerini
  silmek tüm izleri silmez. Kişiye özel dosya bellekte üretilir, diske yazılmaz. PDF işleri ayrı süreçlerde
  çalışır; uzun bir soruşturma indirmeleri bekletmez.
- **İndirme kayıtları ve toplu indirme uyarısı.** Yönetici kimin, neyi, ne zaman, hangi IP ve tarayıcıyla
  indirdiğini görür. Son 7 günde saatlik sınıra ulaşan kullanıcılar işaretlenir.
- **Sızıntı soruşturması.** Kodu elle girin ya da sızan PDF'i, ekran görüntüsünü veya fotoğrafı yükleyin. Üst
  veri silinmiş, sayfalar ayrılmış veya kenarlar kırpılmış olsa bile kod bulunur. Görseller ve metni olmayan
  sayfalar OCR (Tesseract) ile okunur; yanlış okunan bir kod en yakın kayıtlı kodlarla eşleştirilir, hiç kod
  yoksa filigranda adı veya numarası geçen hesaplar önerilir.
- **Denetim kaydı.** Yönetici işlemleri, soruşturmalar ve hesap güvenliği olayları (kilitlenme, parola ve
  2FA değişiklikleri) tarih ve IP ile `/admin/audit` sayfasında tutulur.
- **Otomatik saklama süresi.** İndirme kayıtları ve süresi dolan oturumlar 60 gün, denetim kayıtları 365 gün
  sonra; kapatılan hesaplar, onlara bağlı indirme kaydı kalmayınca silinir (hepsi ayarlanabilir).
- **Hesap yönetimi.** Kullanıcı e-postasını ve parolasını değiştirir, iki adımlı doğrulamayı açar ve hesabını
  kapatabilir. Ad soyad ve öğrenci numarası filigranda yer aldığı için değiştirilemez.
- **E-posta ile ders bildirimi.** Kullanıcılar `/account/courses` sayfasında ders takip eder (henüz notu
  olmayan dersler de olur); bu derslerde not paylaşılınca e-posta alır. Notlar 10 dakika toplanır, art arda
  gelen yüklemeler tek e-postada gider. E-posta yalnızca bağlantıyla doğrulanmış adreslere, bir SMTP relay
  üzerinden gönderilir; her e-postada tek tıkla abonelikten çıkma bağlantısı vardır. Bkz.
  [E-posta bildirimleri](#e-posta-bildirimleri).
- **Parola sıfırlama.** E-posta ayarlıysa giriş sayfasındaki "Şifremi unuttum" aktif hesaplara tek kullanımlık
  (1 saat geçerli) bir bağlantı gönderir; kayıtlı olmayan adres için de aynı yanıt verilir. E-posta yoksa veya
  kullanıcı e-postasına ulaşamıyorsa yönetici tek kullanımlık (24 saat geçerli) bir bağlantı üretip iletir.
  Son yönetici için `python -m app.cli reset-password` vardır.
- **İki adımlı doğrulama (TOTP).** Öğrenciler için isteğe bağlı, yöneticiler için zorunlu
  (`ADMIN_2FA_REQUIRED`).
- **KVKK aydınlatma metni ve kaynak kodu bağlantısı.** Metin, neyin işaretlendiğini ve kaydedildiğini
  açıkça belirtir. AGPL gereği her sayfada kaynak koduna bağlantı bulunur.

## Teknoloji yığını

| Alan | Teknoloji |
|---|---|
| Dil | Python 3.12 |
| Web çatısı | FastAPI 0.165, Starlette, Uvicorn 0.54 (ASGI sunucusu) |
| Şablonlar ve arayüz | Jinja2 3.1 ile sunucu tarafı render, düz HTML ve CSS. JavaScript çatısı yok, istemci tarafı JavaScript yok. |
| Veritabanı | SQLAlchemy 2.1 ile SQLite (PostgreSQL'e geçilebilecek şekilde yazıldı) |
| Migration | Alembic 1.20 |
| Yapılandırma | pydantic-settings 2.16, `.env` dosyası ve ortam değişkenleri |
| Parola | argon2-cffi 25.1 (Argon2id) |
| PDF işleme ve filigran | PyMuPDF 1.28 (AGPL-3.0), ayrı işçi süreçlerde |
| OCR (sızıntı soruşturması) | Tesseract (Türkçe + İngilizce), Docker imajında |
| İki adımlı doğrulama | TOTP (RFC 6238, yerleşik), QR kod için segno 1.6 |
| Ofis dönüştürme | LibreOffice (arka planda çalışan, arayüzsüz), Docker imajında |
| Konteyner | Docker, Docker Compose; Debian tabanlı `python:3.12-slim` imajı |
| Testler | pytest 9.2, FastAPI test istemcisi |

Proje yapısı: `app/` (uygulama: yönlendiriciler, modeller, filigran, dönüştürme, saklama süresi),
`migrations/` (Alembic), `tests/`, `docker-compose.yml`, `Dockerfile`.

## Hızlı kurulum (Docker)

Gerekenler: Docker ve Docker Compose. LibreOffice imajın içinde kuruludur.

1. `.env.example` dosyasını `.env` adıyla kopyalayın.
2. `SECRET_KEY` üretip `.env` içine yazın:
   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(48))"
   ```
3. Başlatın ve ilk yöneticiyi oluşturun:
   ```bash
   docker compose up --build -d
   docker compose exec web python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
   ```
4. Tarayıcı: http://127.0.0.1:8000

Veritabanı ve yüklenen dosyalar `storage` adlı Docker volume'unda tutulur. Migration'lar başlangıçta
otomatik uygulanır.

| İşlem | Komut |
|---|---|
| Günlükleri izle | `docker compose logs -f web` |
| Durdur (veriler kalır) | `docker compose down` |
| **Tüm verileri sil** | `docker compose down -v` |

## Kullanım

1. Öğrenciler `/register` sayfasından kayıt olur (durum: onay bekliyor).
2. Yönetici `/admin/users` sayfasından onaylar veya engeller.
3. Öğrenciler ve yönetici `/upload` sayfasından not yükler; öğrenci kendi notlarını `/my-notes`
   sayfasında izler, düzenler ve yayından kaldırır. Yönetici `/admin/documents` sayfasından notları düzenler
   ve pasife alır.
4. Öğrenciler ana sayfada arama yapıp kişiye özel PDF indirir (kullanıcı başına saatte 30).
5. Yönetici `/admin/downloads`, `/admin/investigate` ve `/admin/audit` sayfalarını kullanır, `/admin/users`
   sayfasından parola sıfırlama bağlantısı üretir. Yöneticiler ilk girişte iki adımlı doğrulamayı kurar.
6. Herkes `/account` sayfasından e-postasını ve parolasını değiştirebilir, iki adımlı doğrulamayı açabilir
   ve hesabını kapatabilir.

## Ayarlar

`.env` dosyasından veya ortam değişkenlerinden okunur. Değişiklikten sonra `docker compose up -d`.

| Değişken | Varsayılan | Açıklama |
|---|---|---|
| `SECRET_KEY` | (zorunlu) | En az 32 karakter, rastgele. Değişirse herkesin oturumu kapanır. |
| `DEBUG` | `false` | Yalnızca geliştirmede `true` (`/docs` açılır). |
| `DATABASE_URL` | `sqlite:///storage/app.db` | Docker'da compose dosyası belirler. |
| `STORAGE_DIR` | `storage` | Yüklenen dosyalar. Docker'da compose dosyası belirler. |
| `MAX_UPLOAD_MB` | `50` | En büyük yükleme boyutu. |
| `SOFFICE_PATH` | boş | LibreOffice yolu; boşsa otomatik bulunur. |
| `CONVERSION_TIMEOUT_SECONDS` | `60` | Dönüştürme zaman aşımı. |
| `SESSION_IDLE_MINUTES` | `480` | İşlem yapılmazsa oturumun kapanacağı süre. |
| `SESSION_MAX_DAYS` | `7` | Oturumun en uzun ömrü. |
| `COOKIE_SECURE` | `true` | Canlıda `true` kalmalı. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Güvenilen vekil adresi (bkz. [Deploy](#deploy)). |
| `CLIENT_IP_HEADER` | boş | Ziyaretçi IP'sini taşıyan başlık. Cloudflare arkasında `CF-Connecting-IP`. |
| `KVKK_CONTROLLER_NAME` | yer tutucu | Aydınlatma metnindeki veri sorumlusu. |
| `KVKK_CONTACT_EMAIL` | yer tutucu | Aydınlatma metnindeki iletişim adresi. |
| `RETENTION_DAYS` | `60` | İndirme kayıtlarının (ve `scripts/backup.sh` yedeklerinin) silineceği gün sayısı. |
| `AUDIT_RETENTION_DAYS` | `365` | Denetim kayıtlarının silineceği gün sayısı. |
| `ADMIN_2FA_REQUIRED` | `true` | Yöneticiler iki adımlı doğrulamayı kurmak zorundadır. |
| `PDF_WORKERS` / `PDF_HEAVY_WORKERS` | `2` / `1` | İndirmeler / yükleme ve soruşturmalar için işçi süreç sayısı. `0`: web sürecinde çalışır. |
| `OCR_LANGUAGES` | `tur+eng` | Soruşturmada kullanılan Tesseract dilleri. |
| `CONVERTER_SPOOL_DIR` | boş | Dönüştürücü konteynerin ortak klasörü. Compose ayarlar; boşsa web sürecinde dönüştürülür. |
| `BACKUP_AGE_RECIPIENT` | boş | `scripts/backup.sh`'ın yedekleri şifrelediği `age` açık anahtarı. |
| `PUBLIC_BASE_URL` | boş | Sitenin adresi, örn. `https://notlar.example.com`. E-postalardaki bağlantılar buraya gider. |
| `SMTP_HOST` / `SMTP_PORT` | boş / `587` | SMTP relay. `SMTP_HOST`, `MAIL_FROM` ve `PUBLIC_BASE_URL` dolu olmadan e-posta gönderilmez. |
| `SMTP_SECURITY` | `starttls` | `starttls` (587), `ssl` (465) veya `none` (yalnızca yerel deneme sunucusu). |
| `SMTP_USERNAME` / `SMTP_PASSWORD` | boş | Relay giriş bilgileri. |
| `MAIL_FROM` | boş | Gönderen adresi, örn. `notify@example.com`. Alan adı relay'de doğrulanmış olmalı. |
| `NOTIFY_DELAY_MINUTES` | `10` | Yeni notlar tek e-postada gitmeden önce bu kadar dakika toplanır. |
| `MAIL_DAILY_LIMIT` | `250` | Günlük e-posta sınırı (Türkiye saati). Bildirimler %80'de durur, ertesi gün devam eder; parola sıfırlama ve doğrulama mailleri kalanı kullanır. `0` = sınırsız. |
| `SOURCE_CODE_URL` | bu deponun adresi | Sayfa altındaki kaynak kodu bağlantısı (AGPL). |

## Deploy

Uygulama yalnızca `127.0.0.1:8000` adresini dinler. İnternete **HTTPS sağlayan bir ters vekil sunucu**
üzerinden açın; portu doğrudan dışarıya açmayın.

### Seçenek A: nginx

Örnek yapılandırma (sertifika yollarını değiştirin; Let's Encrypt uygundur). Bu örnek canlı bir sunucuda
denenmemiştir, `nginx -t` ile kontrol edin:

```nginx
server {
    listen 80;
    server_name notlar.example.com;
    return 301 https://$host$request_uri;
}

server {
    listen 443 ssl;
    server_name notlar.example.com;
    ssl_certificate     /etc/letsencrypt/live/notlar.example.com/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/live/notlar.example.com/privkey.pem;

    client_max_body_size 51m;     # MAX_UPLOAD_MB + 1
    proxy_read_timeout 180s;      # Word/PowerPoint dönüştürme süresi

    location / {
        proxy_pass http://127.0.0.1:8000;
        proxy_set_header Host $host;
        # Üzerine yazın, eklemeyin ($proxy_add_x_forwarded_for kullanmayın):
        # aksi halde istemci kendi IP adresini sahte gösterebilir.
        proxy_set_header X-Forwarded-For $remote_addr;
        proxy_set_header X-Forwarded-Proto $scheme;
    }
}
```

`.env` dosyasına ekleyin:

```
FORWARDED_ALLOW_IPS=*
```

Docker'da istekler uygulamaya Docker ağının adresinden geldiği için bu ayar gereklidir. `*` yalnızca port
`127.0.0.1`'e bağlı kaldığı ve vekil başlığın üzerine yazdığı sürece güvenlidir. Ayarlanmazsa indirme
kayıtlarında vekilin adresi görünür, tüm kullanıcılar tek bir giriş sınırını paylaşır ve HSTS başlığı gönderilmez.

Kontrol: yayından sonra kendi bağlantınızdan bir dosya indirin ve `/admin/downloads` sayfasında genel IP
adresinizin göründüğünü doğrulayın.

### Seçenek B: Cloudflare Tunnel

Tünelin servis adresini `http://localhost:8000` olarak ayarlayın ve `.env` dosyasına ekleyin:

```
FORWARDED_ALLOW_IPS=*
CLIENT_IP_HEADER=CF-Connecting-IP
```

- `CLIENT_IP_HEADER` **zorunludur**. Cloudflare, ziyaretçinin kendi gönderdiği `X-Forwarded-For` değerini
  korur ve gerçek adresi sona ekler; bu ayar olmadan IP sahte gösterilebilir ve IP sınırları aşılabilir.
- `docker-compose.yml` içindeki `127.0.0.1:8000` bağlamasını koruyun; yukarıdaki iki ayar yalnızca port dış
  dünyadan erişilemediği için güvenlidir.
- Cloudflare'de **Remove visitor IP headers** seçeneğini açmayın. Başlık gelmezse IP `unknown` olarak kaydedilir
  ve tüm kullanıcılar tek bir sınırı paylaşır.
- Cloudflare HTTPS'i sonlandırır; parolalar ve indirmeler onun sunucularından açık metin olarak geçer.
  Aydınlatma metninize bunu yazın.

## E-posta bildirimleri

Uygulama e-postayı bir **SMTP relay** servisine (Brevo, Resend, Amazon SES, Mailgun, okulun e-posta sunucusu
vb.) verir, teslimatı o yapar. Ev bağlantısında kendi e-posta sunucunuzu (Postfix, Stalwart) çalıştırmak
işe yaramaz: ev IP'leri engel listelerindedir ve servis sağlayıcılar 25. portu kapatır. Relay ayrıca
e-postayı alan adınız adına imzalar, böylece spam'e düşmez. Brevo (ücretsiz plan: günde 300 e-posta) ve
DNS'i Cloudflare'da olan bir alan adıyla örnek:

1. Brevo hesabı açın. **Senders, domains & dedicated IPs → Domains** altında alan adınızı ekleyin
   (`notify@example.com` için `example.com`).
2. Brevo birkaç DNS kaydı gösterir (doğrulama kodu, DKIM, DMARC). Her birini Cloudflare panelinde
   **DNS → Records** altına ekleyin. CNAME kayıtlarını **DNS only** (gri bulut) yapın, proxy'lemeyin:
   proxy'lenen kayıt DKIM'i bozar. Sonra Brevo'da **Verify**'a basın.
3. Alan adında DMARC kaydı yoksa ekleyin (TXT, ad `_dmarc`):
   `v=DMARC1; p=none; rua=mailto:<okuduğunuz bir adres>`. Birkaç hafta sorun çıkmazsa `p=none` yerine
   `p=quarantine` yazın.
4. **SMTP & API → SMTP** altında bir SMTP anahtarı oluşturun. `.env` dosyasına ekleyin:
   ```
   PUBLIC_BASE_URL=https://notlar.example.com
   SMTP_HOST=smtp-relay.brevo.com
   SMTP_PORT=587
   SMTP_USERNAME=<Brevo'nun gösterdiği SMTP login>
   SMTP_PASSWORD=<SMTP anahtarı>
   MAIL_FROM=notify@example.com
   ```
5. Uygulayın ve deneme e-postası gönderin:
   ```bash
   docker compose up -d
   docker compose exec web python -m app.cli send-test-mail --to siz@example.com
   ```
   Gmail'de **Orijinali göster** ekranında `SPF: PASS`, `DKIM: PASS` ve `DMARC: PASS` görünmelidir.

Diğer relay'ler de aynı şekilde çalışır: sunucu, port ve giriş bilgileri `SMTP_*` ayarlarına, DNS kayıtları
Cloudflare'a girer.

**Kendi e-posta sunucunuz (ör. VPS'te Stalwart).** Gönderen için bir posta kutusu açın
(`notify@example.com`) ve onunla giriş yapın:

```
SMTP_HOST=mail.example.com
SMTP_PORT=465
SMTP_SECURITY=ssl
SMTP_USERNAME=notify@example.com
SMTP_PASSWORD=<posta kutusunun parolası>
MAIL_FROM=notify@example.com
```

Sunucunun e-postayı Gmail ve diğerlerine kendisi teslim edebilmesi için: dışarı giden 25. port açık olmalı
(birçok bulut sağlayıcı istenene kadar kapatır), IP'nin ters DNS (PTR) kaydı sunucunun adını göstermeli
(Cloudflare'da değil, sağlayıcının panelinde ayarlanır), DKIM anahtarı DNS'te yayınlanmalı ve alan adının SPF
kaydı sunucuyu içermeli (ör. `v=spf1 mx ~all`). Bunlar olmadan e-posta reddedilir veya spam'e düşer. Diğer
yol: sunucu giden postayı bir relay'e versin (Stalwart'ta "relay host" yönlendirmesi), imzayı relay atsın.

Notlar:

- `PUBLIC_BASE_URL` sabit bir adres olmalı. Cloudflare **Quick Tunnel** (`baslat.bat`) her başlatmada yeni bir
  `trycloudflare.com` adresi alır; e-postalardaki bağlantılar çalışmaz olur. Kendi alt alan adınızla adlı bir
  tünel kullanın (Cloudflare paneli: **Zero Trust → Networks → Tunnels**).
- Kullanıcılar bildirim almadan önce adreslerini `/account/courses` sayfasından doğrular; adres
  değişince yeniden doğrulama gerekir.
- E-posta adresleri ve not başlıkları relay servisinden geçer. Servisi aydınlatma metninde belirtin (veriyi
  yurt dışında tutabilir; KVKK maddesine bakın).
- Alan adı e-posta almıyorsa `MAIL_FROM` adresine yazılan yanıtlar kaybolur. Yönlendirmek için alan adında
  Cloudflare **Email Routing**'i açın.

## Yedekleme ve geri yükleme

Yedek; veritabanını ve yüklenen dosyaları birlikte içerir. `.env` dosyasını ayrıca saklayın.

> Yedekler kişisel veri (ad, e-posta, öğrenci no, IP, parola özetleri) içerir. Şifreli, erişimi kısıtlı ve
> sunucudan ayrı bir yerde tutun.

### Yedek alma

`scripts/backup.sh` site çalışırken yedek alır: veritabanı SQLite'ın yedekleme arayüzüyle tutarlı kopyalanır,
sonra yüklenen dosyalar eklenir. `BACKUP_AGE_RECIPIENT` ayarlıysa arşivi ve `.env` kopyasını
[age](https://age-encryption.org) ile şifreler; `RETENTION_DAYS` gününden eski yedekleri, aydınlatma metninde
söz verildiği gibi siler.

```bash
age-keygen -o backup-key.txt      # bir kez, kendi bilgisayarınızda; bu dosya sunucuda DURMAMALI
# çıktıdaki açık anahtarı (age1...) sunucudaki .env'e yazın: BACKUP_AGE_RECIPIENT=age1...
./scripts/backup.sh
```

Her gün cron ile (`crontab -e`):

```
30 3 * * * /srv/secure-note/scripts/backup.sh >> $HOME/backups/backup.log 2>&1
```

Yedekleri sunucu dışına da kopyalayın; oradaki 60 günden eski kopyaları siz silin.

### Geri yükleme

**Dikkat:** ikinci komut mevcut tüm verileri kalıcı olarak siler. Önce yedeği kontrol edin; gerekiyorsa
mevcut durumun da yedeğini alın.

```bash
age -d -i backup-key.txt storage-2026-01-31-033000.tar.gz.age > restore.tar.gz   # şifreliyse
docker compose stop
docker compose down -v
docker compose create web
gunzip -c restore.tar.gz | docker compose cp - web:/app/storage
docker compose run --rm --no-deps --user root web chown -R appuser:appuser /app/storage
docker compose up -d
```

`chown` adımı atlanırsa uygulama veritabanına yazamaz. Geri yüklemeyi yılda birkaç kez ayrı bir makinede deneyin.

## Saklama süresi

`RETENTION_DAYS` gününden eski indirme kayıtları kalıcı olarak silinir; süresi dolan oturumlar da temizlenir.
Silme uygulama açılırken ve sonra saatte bir çalışır. Elle çalıştırmak için:

```bash
docker compose exec web python -m app.cli purge
```

Açık hesaplar ve dokümanlar otomatik silinmez; kapatılan hesaplar, indirme kayıtları silinince silinir.
Denetim kayıtları `AUDIT_RETENTION_DAYS` gün sonra silinir. Uygulama erişim günlüğü tutmaz, bu yüzden IP adresleri
birikmez. Ters vekil sunucunun günlükleri ise IP içerir; onları da en fazla 60 gün saklayacak şekilde
ayarlayın (ör. `logrotate` ile).

Bir indirme kaydı silindikten sonra, o kodu taşıyan sızmış bir dosya artık bir kişiye bağlanamaz. Dosyadaki
görünür ad ve numara ise okunmaya devam eder.

## Güvenlik

- Parolalar Argon2id ile özetlenir; 10 ile 128 karakter olmalıdır.
- Sunucu tarafı oturum. Çerez imzalı, `HttpOnly`, `Secure`, `SameSite=Lax`. Veritabanında yalnızca
  oturum belirtecinin özeti tutulur.
- Her hesap için iki adımlı doğrulama (TOTP, RFC 6238); yöneticiler için zorunlu. Kodlar tekrar
  kullanılamaz; kullanıcı başına 15 dakikada 5 hatalı kod.
- Tüm POST istekleri CSRF belirteciyle korunur. Başka sitelerden açılan indirme bağlantıları reddedilir
  (`Sec-Fetch-Site` ve `Referer` denetimi).
- Sınırlar: IP + e-posta başına 15 dakikada 5 hatalı giriş; IP başına 15 dakikada 50 hatalı giriş; IP
  başına saatte 30 kayıt; kullanıcı başına saatte 30 indirme; hesap sayfasında mevcut parola için kullanıcı
  başına 15 dakikada 5 deneme.
- Yüklenen dosyalar web kökünün dışında, rastgele adlarla saklanır ve yalnızca yetkili bir adresten sunulur.
  Yüklemeler uzantı ve içerik olarak denetlenir.
- Öğrenci yüklemeleri: yalnızca `.pdf`, `.docx`, `.pptx`, günde 10 not, saatte 20 deneme; aynı dosya ve
  daha önce indirilmiş kopyalar kabul edilmez. Dışarıdan içerik yükleyen ofis dosyaları reddedilir,
  LibreOffice makrolar ve bağlantılı içerik kapalı çalışır, PDF'lerden betik, ek dosya ve otomatik eylemler
  temizlenir.
- İstek boyutu sınırlıdır (formlar için 64 KB, yüklemeler için `MAX_UPLOAD_MB`; yükleme boyutu yalnızca
  imzalı oturum çereziyle, böylece giriş yapmamış biri büyük veri gönderemez).
- LibreOffice ayrı bir konteynerde çalışır: ağ yok, veritabanı, yüklenen dosyalar ve `SECRET_KEY` yok; yalnızca
  ortak bir kuyruk klasörünü görür. İki konteyner de salt okunur kök dosya sistemi, Linux yetkileri olmadan,
  `no-new-privileges` ve bellek sınırıyla çalışır.
- SQLite WAL modunda ve bekleme süresiyle çalışır; okuyanlar yazanı beklemez.
- Yanıt başlıkları ([app/headers.py](app/headers.py)): sıkı `Content-Security-Policy` (`default-src 'none'`),
  `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`, `Cross-Origin-Opener-Policy`,
  `Cross-Origin-Resource-Policy`, `Permissions-Policy`, HTTPS'te `Strict-Transport-Security`; sayfalarda
  `Cache-Control: no-store`.
- Sunucu hataları genel bir sayfa gösterir; ayrıntılar yalnızca günlüğe yazılır.

## Sınırlar

- Ekran görüntüsü, fotoğraf ve çıktılarda yalnızca görünür filigran kalır. Yeterince netse OCR onu okur;
  bulanık veya çok kırpılmış fotoğraflar okunamayabilir.
- PDF araçlarını bilen biri yeterince uğraşırsa izleri yine de temizleyebilir.
- Öğrenci yüklemeleri yayından önce incelenmez; uygunsuz veya telifli içeriği yönetici takip etmelidir.
- E-posta ayarlanmadan önce onaylanmış hesapların adresleri doğrulanmamış olabilir; sıfırlama bağlantısı ve
  bildirimler yine o adrese gider. Bu kullanıcılar adreslerini `/account/courses` sayfasından doğrular.
- Bildirim e-postalarını web süreci gönderir (en geç dakikada bir). Birden fazla web süreci çalışırsa her biri
  gönderir (varsayılan kurulumda tek süreç vardır).
- Çok eski tarayıcılar ne `Sec-Fetch-Site` ne `Referer` gönderir; bu durumda başka siteden gelen indirme
  bağlantısı ayırt edilemez.
- IPv6 adresleri sık değişebilir; IP başına sınırlar adres değiştirmeye karşı tam koruma sağlamaz.
- Veritabanı olarak yalnızca SQLite denenmiştir.

## Yerel geliştirme

```bash
python -m venv .venv
.venv\Scripts\activate            # Linux/macOS: source .venv/bin/activate
pip install -r requirements-dev.txt

copy .env.example .env            # Linux/macOS: cp .env.example .env
# .env içindeki SECRET_KEY'i değiştirin

alembic upgrade head
python -m app.cli create-admin --email admin@example.com --name "Ad Soyad"
uvicorn app.main:app --reload
```

Testler: `pytest`, lint: `ruff check app tests migrations/env.py`. LibreOffice veya Tesseract kurulu
değilse ilgili testler atlanır. CI (GitHub Actions) her şeyi Docker imajında çalıştırır, orada hiçbir test
atlanmaz; Dependabot her hafta bağımlılık güncellemesi önerir.

Filigranı web uygulaması olmadan denemek (sonuç `storage/sample/filigranli.pdf`):

```bash
python -m app.cli watermark-sample
python -m app.cli watermark-sample --input ders.pdf --output sonuc.pdf --name "Ad Soyad" --student-no 123
```

Model değiştikten sonra:

```bash
alembic revision --autogenerate -m "aciklama"
alembic upgrade head
```

## Güncelleme

Adım adım liste ve sürüm notları: [docs/GUNCELLEME.md](docs/GUNCELLEME.md).
Sunucuda tek komut: `./scripts/update.sh`. Veri volume'unun yedeğini alır, kodu çeker, yeniden derler
ve uygulamanın yanıt verdiğini kontrol eder. Veriyi silmez.

## Sorun giderme

| Belirti | Olası neden |
|---|---|
| Konteyner sürekli yeniden başlıyor | `SECRET_KEY` eksik, kısa veya `change-me`. `docker compose logs web` ile bakın. |
| Giriş yapılıyor ama giriş sayfasına dönülüyor | Site HTTP ile açılıyor; `Secure` çerez gönderilmiyor. HTTPS kullanın. `COOKIE_SECURE=false` yalnızca yerel geliştirmede. |
| "Form doğrulanamadı" | Sayfa uzun süre açık kalmış; yenileyin. |
| Word/PowerPoint yüklenemiyor | Dosya bozuk veya parolalı ya da dönüştürme süresi aşıldı. Docker dışında LibreOffice eksik olabilir. |
| Yönetici parolası unutuldu | `docker compose exec web python -m app.cli reset-password --email admin@example.com` |
| Yönetici 2FA telefonunu kaybetti | `docker compose exec web python -m app.cli disable-2fa --email admin@example.com` |
| Word/PowerPoint yüklerken "dönüştürme servisi çalışmıyor" | `docker compose ps converter` ve `docker compose logs converter` ile bakın. |
| `port is already allocated` | 8000 portunu başka bir program veya eski bir kurulum kullanıyor. |

## Yayın öncesi kontrol listesi

- [ ] **Lisans (AGPL):** `SOURCE_CODE_URL` adresi kullanıcılara açık olmalı ve çalışan sürümle aynı kodu
      göstermelidir. Depo private ise bağlantı çalışmaz.
- [ ] **KVKK:** [Aydınlatma metni](app/templates/kvkk.html) taslaktır; hukuki sebepleri ve hesap bilgilerinin
      saklama süresini bir uzmana kontrol ettirin. `KVKK_CONTROLLER_NAME` ve `KVKK_CONTACT_EMAIL` sunucudaki
      `.env` dosyasında dolu olmalı. E-posta bildirimleri açıksa relay servisi (yurt dışına aktarım) metne
      eklenmeli.
- [ ] `.env`: yeni ve güçlü `SECRET_KEY`, `DEBUG=false`, `COOKIE_SECURE=true`.
- [ ] HTTPS ters vekil kuruldu, `FORWARDED_ALLOW_IPS` ayarlandı ve gerçek IP görünüyor.
- [ ] Deneme hesapları ve dokümanları temizlendi (temiz bir volume ile başlamak en kolayı).
- [ ] `BACKUP_AGE_RECIPIENT` ayarlı, `scripts/backup.sh` cron ile her gün çalışıyor ve geri yükleme bir kez denendi.
- [ ] Tüm yöneticiler iki adımlı doğrulamayı kurdu.
- [ ] Docker ve Python bağımlılıkları için güvenlik güncellemeleri takip ediliyor.

## Lisans

Copyright (C) 2026 Orkun Keçeli

Bu program özgür yazılımdır; GNU Affero Genel Kamu Lisansı'nın 3. sürümü veya (tercihinize göre) daha sonraki
bir sürümü koşullarıyla dağıtabilir ve değiştirebilirsiniz. Program hiçbir garanti verilmeden sunulur.
Tam metin: [LICENSE](LICENSE).

PDF işleme için kullanılan [PyMuPDF](https://github.com/pymupdf/PyMuPDF) AGPL-3.0 lisanslıdır.
