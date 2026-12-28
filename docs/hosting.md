# Hosting

The whole product runs as one Docker container on [Render](https://render.com), with its database on [Neon](https://neon.com). `render.yaml` describes the service and `deploy/` builds it.

**Cost:** nothing, on the free plans of both. That is enough to show the CRM, not to run a business:
- It sleeps after 15 minutes without visitors. The next visit waits a minute or more, and **no phone call is answered, no callback made and no summary written while it sleeps**. Open the site before a demo.
- There is no disk. **Recordings and uploaded pictures are lost** at every sleep, restart and update. Everything in the database stays.
- It has a tenth of a processor and 512 MB of memory, of which about 420 MB is used before any call. Expect live voice to stutter or fail.

**For real calls,** in `render.yaml` set `plan: 1c-2g` and add this beside it, about $26 a month:

```yaml
    disk:
      name: data
      mountPath: /data
      sizeGB: 5
```

While the server is awake, its worker asks the database for jobs every two seconds. Watch **Usage** in Neon, as its free plan can run out.

## 1. Neon
Create a project with **Postgres 17** in **AWS Asia Pacific (Singapore)**, the same place as the server. Copy the connection string. Do not create roles there: the first start makes its own restricted one.

## 2. Render
**New → Blueprint**, then choose this repository. Render asks for these:

| Name | What to enter |
|---|---|
| `PUBLIC_URL` | `https://realestate-os.onrender.com`, or your own domain. If Render gives the service another address, correct this under **Environment** afterwards, or logging in fails |
| `DATABASE_OWNER_URL` | Neon's connection string, exactly as Neon gives it |
| `OPENAI_API_KEY`, `GEMINI_API_KEY` | From `services/backend/.env` |
| `EXOTEL_WS_USER`, `EXOTEL_WS_PASSWORD` | From `services/backend/.env` |
| `EXOTEL_ACCOUNT_SID`, `EXOTEL_API_KEY`, `EXOTEL_API_TOKEN` | From `services/backend/.env` |
| `OUTBOUND_MODE` | `off` on the free plan. `test` allows calls to the numbers below |
| `OUTBOUND_TEST_NUMBERS` | The phones that may ring, such as `+919876543210`, separated by commas |

If your Exotel account is in Mumbai, change `EXOTEL_API_HOST` to `api.in.exotel.com` in `render.yaml`.

The first build takes several minutes. It is ready when the log says `started, listening on port 10000`.

## 3. Your own domain (optional)
In Render: **Settings → Custom Domains → Add**, and enter the domain. At your DNS provider add a **CNAME** record with the first part of the name (`crm` for `crm.example.com`) and the `….onrender.com` address that Render shows. Then press **Verify**. The microphone and phone calls work only once `https://` does.

## 4. A company to show
The free plan has no Shell, so run this on your computer, after the first start. Make a file `deploy/.env.admin`, which git ignores, with four lines copied from **Environment** in Render, without quotes: `PUBLIC_URL`, `DATABASE_OWNER_URL`, `APP_DB_PASSWORD` and `OPENAI_API_KEY`. Then, from the repository root in PowerShell:

```powershell
docker build -f deploy/Dockerfile -t realestate-os:local .
docker run --rm --env-file deploy/.env.admin realestate-os:local sh -c "crm prepare-demo && cat /data/reviewer-logins.txt"
```

Keep the logins it prints: they are not stored anywhere. The demo listings' pictures stay behind on your computer, so they are missing on the site.

On a paid plan use Render's **Shell** instead, which keeps the pictures:

```sh
crm prepare-demo --line <your Exotel number>
cat /data/reviewer-logins.txt
crm record-approval --org demo-… --caller-id <your Exotel number> --reference "<what was approved>" --approved-by "<name>" --valid-until YYYY-MM-DD
```

`crm` runs every command that `python -m app.cli` does. Then sign in and turn callbacks on in **Settings → Callbacks**. For people to ring in, see [Phone calls](pitch-guide.md#phone-calls) and use your domain in place of the tunnel's address.

## Check after the first start
- `https://<domain>/healthz` says `ok`.
- On a paid plan: one browser call and one phone call, with the recording and summary.
- The login limit cannot be avoided with a made-up address. This should print `401` twenty times and then `429`. If it never prints `429`, do not share the link until that is fixed:
  ```sh
  for i in $(seq 1 22); do curl -s -o /dev/null -w "%{http_code} " -H "X-Requested-With: realestate-os" -H "Content-Type: application/json" -H "CF-Connecting-IP: 203.0.113.$i" -d "{\"email\":\"check$i@example.com\",\"password\":\"wrong-password\"}" https://<domain>/api/auth/login; done; echo
  ```
  It blocks your own address too, for up to 15 minutes.

## Running it
- **Updating:** push, then **Manual Deploy** in Render. It never updates by itself. The site is down for a short time and calls in progress are cut, so never update during a demo.
- **Stop all phone calls:** switch callbacks off in Settings, or set `OUTBOUND_MODE` to `off`.
- **If something fails to start,** the log says which setting is wrong and never prints its value.
- **Backups:** on a paid plan Render keeps daily copies of the storage for seven days. Restoring has not been rehearsed.

## Not tried yet
The container is tested on a computer with an ordinary Postgres. With the free plan's limits it started in a minute and logins took two seconds. Render, Neon and calls under those limits are not tried.
