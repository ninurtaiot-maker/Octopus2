# Octopus → Railway (public HTTPS URL)

You chose **Railway**. You do **not** need GitHub knowledge beyond creating a free account once.

## A. Create free GitHub account (one time)

1. Go to https://github.com/signup  
2. Register with your email, verify email.  
3. You do **not** need to write code on GitHub — it is only a place to store the Octopus folder so Railway can read it.

## B. Put Octopus on GitHub

### Option 1 — Website only (easiest)

1. On GitHub: **New repository**  
   - Name: `octopus-mvp`  
   - Public or Private (Private is fine)  
   - **Do not** add README if you will upload files yourself  
2. On the empty repo page, look for **uploading an existing file** (or “Add file” → Upload files).  
3. From your PC, open the `octopus-mvp` folder and upload **everything inside it**:  
   - `app.py`  
   - `requirements.txt`  
   - `Procfile`  
   - `railway.toml`  
   - whole `templates` folder (drag the folder or all HTML files into `templates/`)  
4. Commit / Save.

### Option 2 — GitHub Desktop (if you prefer an app)

Install https://desktop.github.com/ → sign in → create repo from the `octopus-mvp` folder → Publish.

## C. Railway project

1. Go to https://railway.app → Sign in **with GitHub**.  
2. **New Project** → **Deploy from GitHub repo** → choose `octopus-mvp`.  
3. Railway builds and deploys. Wait until status is **Success**.  
4. Open the service → **Settings** → **Networking** → **Generate domain**.  
5. You get a URL like `https://octopus-mvp-production-xxxx.up.railway.app`.

## D. Environment variables (recommended)

In Railway → your service → **Variables**, add:

| Name | Value |
|------|--------|
| `OCTOPUS_SECRET` | any long random string (e.g. password generator, 32+ chars) |
| `OCTOPUS_PRODUCTION` | `1` |

Optional later (keep data across redeploys):

| Name | Value |
|------|--------|
| `OCTOPUS_DB` | `/data/octopus.db` |

Then add a **Volume** mounted at `/data` (Railway service → Volumes).

## E. Test

Open the Railway HTTPS URL → login:

- `theatre.lead@aar.demo` / `demo1234`  
- `supplier@orthopharm.demo` / `demo1234`  

## F. Cost

Railway bills for usage. Pilot often stays in a small monthly range; check their pricing page. Stop or delete the project when you are not piloting to avoid idle cost.

## Troubleshooting

| Issue | Try |
|--------|-----|
| Build failed | Confirm `requirements.txt` and `app.py` are in the **repo root** (not nested in an extra folder) |
| App crashes on start | Check **Deploy Logs** in Railway; share the error |
| Data lost after redeploy | Add volume + `OCTOPUS_DB=/data/octopus.db` |
| 502 / sleeping | Wait 30s and refresh; check service is Running |

When stuck, copy the **red error lines** from Railway Deploy Logs and send them for help.
