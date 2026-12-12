# Deployment runbook

How to go from an empty OCI Always Free account to `https://<domain>/cnn/predict`, and
how to ship updates afterwards. Architecture context: [ARCHITECTURE.md](ARCHITECTURE.md).

```
laptop: train -> export -> push_model.py ──────────────► OCI Object Storage (models/<name>/v{n}/)
                                                              │ pulled at container start
GitHub: push to main -> test -> build image -> GHCR           ▼
                                   └─ deploy.sh (ssh) ─► VM: nginx :443 ─► /cnn/ → cnn container :8001
                                                                        └► /rnn/ → rnn container :8002
```

Models and code ship independently: a new model needs no image rebuild, and a new
image doesn't change which model version is served.

---

## 1. One-time OCI setup (console)

| What | Where | Notes |
|---|---|---|
| **Bucket** | Storage → Buckets → Create | Name `ml-models`, Standard tier, **private** (the default). |
| **Namespace** | Profile menu → Tenancy → *Object storage namespace* | Used in the S3 endpoint. |
| **S3 keys** | Profile → My profile → *Customer secret keys* → Generate | Gives the access key + secret for `OCI_S3_*`. The secret is shown **once**. |
| **VM** | Compute → Instances → Create | Image **Oracle Linux 8/9** (the default; user `opc`) or **Canonical Ubuntu 24.04** (user `ubuntu`); `setup.sh` handles both. The commands below use `ubuntu@`, so substitute `opc@` on Oracle Linux. Preferred shape: **VM.Standard.A1.Flex** (arm64), e.g. 2 OCPU / 12 GB. If you get "out of capacity", retry later or try another availability domain. **VM.Standard.E2.1.Micro** (amd64, 1 OCPU / 1 GB) also works for **one** model: set `COMPOSE_PROFILES=cnn`. `setup.sh` adds 2 GB of swap on small-RAM machines. Assign a public IPv4 and save the SSH key pair. |
| **Ingress** | VCN → the subnet's Security List → Add ingress rules | TCP 80 and 443 from `0.0.0.0/0`. Restrict TCP 22 to your IP. |
| **DNS** *(optional)* | Your DNS provider | An A record pointing at the VM's IP. No domain? `<ip-with-dashes>.sslip.io` works with Let's Encrypt. |

Least privilege (recommended): the VM only needs to **read** models. You can create a
separate IAM user in a group with
`Allow group ml-readers to read objects in compartment <c> where target.bucket.name='ml-models'`
and put *that* user's customer secret key on the VM. Your own key then stays on your laptop for pushing.

## 2. Push a model

On your laptop, with the repo-root `.env` filled from [.env.example](../.env.example):

```bash
pip install -r scripts/requirements.txt
python -m training.export --model cnn          # -> models/cnn/v{n}/ (evaluates + benchmarks)
python scripts/push_model.py --model cnn --dry-run
python scripts/push_model.py --model cnn       # -> models/cnn/v{n}/ in the bucket + latest.json
```

`push_model.py` runs a **regression gate** before uploading anything. It compares the new
`metrics.json` with the version `latest.json` points at: accuracy, macro-F1, per-class recall,
batch-1 p95 latency and model size. The thresholds are in the `gate:` section of
`training/configs/<model>_config.yaml`. If the new model is worse beyond those margins, nothing
is uploaded. Use `--force` to push anyway (the card records `"gate": {"overridden": true}`) or
`--skip-gate` to skip the comparison. Latency is only enforced when both benchmarks ran on the
same hardware; otherwise it is shown as a warning. Run the gate locally first with
`python scripts/model_gate.py --model cnn --new 3 --baseline 2` (or `--baseline remote`).

**The model must be exported with the current `export.py`**, because the server reads
its preprocessing and labels from `metrics.json`. A model exported before this change
won't load, and the container will say so in its logs.

## 3. Provision the VM (once)

```bash
scp -r scripts/vm serving/.env.example ubuntu@<vm-ip>:~/
ssh ubuntu@<vm-ip>
openssl rand -hex 32                            # PROXY_KEY - also goes into Vercel (5b)
sudo DOMAIN=api.example.com EMAIL=you@example.com PROXY_KEY=<key> bash ~/vm/setup.sh
exit                                            # log back in so the docker group applies
ssh ubuntu@<vm-ip>
cp ~/.env.example /opt/ml-app/.env && chmod 600 /opt/ml-app/.env && nano /opt/ml-app/.env
# Only if the GHCR image is private (see section 4); a public image needs no login:
# docker login ghcr.io -u <github-user>     # password: a GitHub PAT with read:packages
```

`setup.sh` installs Docker and the Compose plugin, nginx and certbot. On Oracle Linux
it pulls certbot from EPEL and removes the preinstalled podman/buildah/runc, which
conflict with Docker. It opens 80/443 on the host, separately from the Security List:
iptables on Ubuntu, firewalld on Oracle Linux. On Oracle Linux it also allows nginx
to proxy through SELinux. It also installs the `ml-app` systemd unit and the nginx site, and gets a
TLS certificate if `DOMAIN` and `EMAIL` are set. It is safe to re-run, but it rewrites
the nginx site, so always pass the same `DOMAIN`, `EMAIL` and `PROXY_KEY` again (certbot
then re-adds the HTTPS block from the existing certificate).

With `PROXY_KEY` set, nginx answers `/cnn/*` and `/rnn/*` only when the request carries
`X-Proxy-Key: <key>`. Only the Vercel function sends that header, so the API (including
`/docs`) can't be called directly. Docker's healthchecks and `deploy.sh` talk to the
containers on `127.0.0.1` and aren't affected. Without `PROXY_KEY` the gate is off.

In `/opt/ml-app/.env`, set `IMAGE=ghcr.io/<github-owner-lowercase>/ml-serving` (CI's
deploy rewrites `IMAGE` and `IMAGE_TAG` on every run, so this only matters for manual
starts before the first deploy), the `OCI_*` values and `COMPOSE_PROFILES`. **Only list
models that already have a pushed version**, e.g. `COMPOSE_PROFILES=cnn`. A service with
no model to load will crash-loop, and the deploy will fail its health check.

## 4. GitHub Actions

Settings → Secrets and variables → Actions:

| Secret | Value |
|---|---|
| `VM_HOST` | the VM's public IP or DNS name |
| `VM_USER` | `ubuntu` |
| `VM_SSH_KEY` | private key that can SSH into the VM; a dedicated deploy key is best |
| `VM_KNOWN_HOSTS` | *(recommended)* output of `ssh-keyscan <vm-ip>`; without it the host key is trusted on first use |

| Variable | Value |
|---|---|
| `DEPLOY_ENABLED` | `true`. Until you set it, CI only lints and runs the tests. |
| `IMAGE_REPO` | *(optional)* image name on GHCR, default `ml-serving` |

Also create an environment named `production` (Settings → Environments). Add a
required reviewer there if you want to approve deploys manually.

On every push to `main`, CI tests, builds a multi-arch (`linux/amd64` + `linux/arm64`) image, pushes
`:<sha12>` and `:latest` to `ghcr.io/<owner>/ml-serving`, then runs [scripts/deploy.sh](../scripts/deploy.sh). That
script copies `docker-compose.yml`, sets `IMAGE_TAG` in the VM's `.env`, pulls and restarts,
then waits for the Docker healthchecks. **If the new containers aren't healthy within 5
minutes, it restores the previous `IMAGE_TAG`** and fails the job.

**Image registry: GHCR, not OCIR.** OCIR rejects pushes from Free Tier tenancies
("Free tier account is not supported"), so CI pushes to GitHub Container Registry with the
workflow's built-in `GITHUB_TOKEN`. No registry secrets are needed.

The first push creates the package as **private**. Pick one:

- **Make it public** (simplest): GitHub → your profile → *Packages* → `ml-serving` →
  *Package settings* → *Change visibility* → Public. The VM then pulls with no login. The
  image holds no secrets, because models and credentials come from the VM's `.env` and the
  bucket at runtime.
- **Keep it private**: create a classic PAT with only `read:packages`, then on the VM run
  `docker login ghcr.io -u <github-user>` as the deploy user (password = the PAT).

To deploy by hand from your laptop (Git Bash/WSL):
`VM_HOST=<ip> VM_USER=ubuntu IMAGE_TAG=<tag> SSH_KEY_FILE=~/.ssh/<key> bash scripts/deploy.sh`

## 5. Verify

```bash
K='X-Proxy-Key: <key>'                       # omit if PROXY_KEY isn't set
curl https://<domain>/cnn/health -H "$K"   # {"status":"ok","model_name":"cnn","model_version":1}
curl https://<domain>/cnn/health           # 403 {"detail": "use the web app"} - gate works
curl https://<domain>/cnn/version -H "$K"  # model version, git commit, test metrics, image tag
curl -X POST https://<domain>/cnn/predict -H "$K" -H 'Content-Type: application/json' \
  -d "{\"image_base64\": \"$(base64 -w0 cat.png)\"}"
curl -X POST https://<domain>/rnn/predict -H "$K" -H 'Content-Type: application/json' \
  -d '{"text": "Stocks rallied after the central bank held rates."}'
```

Interactive docs: `https://<domain>/cnn/docs` (a browser can't send the header, so with
`PROXY_KEY` set use an SSH tunnel instead: `ssh -L 8001:127.0.0.1:8001 <vm>`, then
`http://localhost:8001/docs`).

**Load test** (`scripts/load_test.py`): sends concurrent `/predict` requests and reports req/s,
p50/p95/p99 latency and the error rate. Go through the SSH tunnel above so the test bypasses
nginx and the PROXY_KEY gate, and keep concurrency low on the Always Free instance:

```bash
ssh -L 8001:127.0.0.1:8001 <vm>
python scripts/load_test.py --url http://127.0.0.1:8001 --concurrency 2 --requests 100   --max-p95-ms 1000 --max-error-rate 0      # exit code 1 if a threshold is exceeded
```

Through the public URL instead, add `--header "X-Proxy-Key: <key>"`. Locally against
`docker compose up`, use `--url http://127.0.0.1:8001`.

## 5b. Frontend on Vercel (separate from the VM)

The `frontend/` React app (Vite + TypeScript + Tailwind) doesn't run on the Oracle VM,
and CI doesn't build or deploy it. `ci.yml` ignores `frontend/**`, and the serving image
is built from `serving/` only. Vercel deploys it from the same GitHub repo:

1. Go to vercel.com → **Add New → Project** → import `INEcodes/ML-Production-Application`.
2. **Root Directory:** `frontend`. **Framework Preset:** Vite. Leave the build and output
   settings on their defaults: `frontend/vercel.json` sets `npm run build` → `dist/` and
   the SPA fallback that serves `index.html` for `/history`, `/model` and `/about`.
3. **Environment Variables** (Production and Preview):
   - `API_BASE_URL` = `https://<domain>/cnn`
   - `PROXY_KEY` = the key passed to `setup.sh` (mark it **Sensitive**)
   - `ALLOWED_ORIGINS` *(optional)*: comma-separated browser origins the function
     accepts. It defaults to `https://ml-production-application-frontend.vercel.app`,
     so preview deployments get `403 origin not allowed` on `/api/predict` unless you
     add their URLs here.
4. Click **Deploy**. Afterwards every push redeploys it. To skip Vercel builds for
   backend-only commits, set Settings → Git → **Ignored Build Step** to
   `git diff HEAD^ HEAD --quiet -- .`

The browser only calls the page's own `/api/{health,version,predict}`. The function in
`frontend/api/[endpoint].js` forwards those calls to `API_BASE_URL`, so the backend needs
no CORS setup. The function refuses browser requests whose `Origin` isn't in
`ALLOWED_ORIGINS`, and it adds `X-Proxy-Key` so nginx lets the request through. Changing
the backend URL or key means editing the Vercel env var and redeploying.

Local development (Node 20.19+):

```bash
cd frontend
cp .env.example .env        # API_BASE_URL=https://<domain>/cnn, PROXY_KEY=<key>
npm install
npm run dev                 # http://localhost:5173; Vite proxies /api/* like the Vercel function
npm run build               # typecheck + production build (what Vercel runs)
```

## 6. Standing update procedure

**New model** (no image rebuild):

```bash
python -m training.train    --model cnn
python -m training.evaluate --model cnn            # optional: per-class report + confusion matrix
python -m training.export   --model cnn            # evaluates + benchmarks into metrics.json
python scripts/push_model.py --model cnn           # gated; prints the new version, e.g. v4
```

Then on the VM:

- **Pinned version** (recommended): set `CNN_MODEL_VERSION=4` in `/opt/ml-app/.env`, then
  run `docker compose up -d`. Compose recreates only the container whose env changed.
- **`latest`**: run `docker compose restart cnn`. The container re-reads `latest.json` at startup.

Check with `curl .../cnn/version`.

**New code**: merge to `main`. CI builds and deploys it.

## 7. Rollback

| What | How |
|---|---|
| Model | Set `CNN_MODEL_VERSION=<older n>` in `/opt/ml-app/.env`, run `docker compose up -d`. Versions are never overwritten, and a version already cached on the VM needs no download. |
| Code | Set `IMAGE_TAG=<older sha12>` in `/opt/ml-app/.env`, run `docker compose up -d`. Or re-run an older CI deploy job. |

A deploy restarts the single container, so expect a few seconds of 502s. Always Free has
no zero-downtime rollout.

## 8. Troubleshooting

| Symptom | Check |
|---|---|
| Container restarting | `docker compose logs --tail=100 cnn`. Startup errors name the cause: missing env var, no `latest.json` (nothing pushed yet), sha256 mismatch, or missing preprocessing block (re-export). |
| `exec format error` | The image doesn't match the VM's CPU (`uname -m`). CI builds amd64 and arm64 unless the `IMAGE_PLATFORMS` variable narrows it. A laptop build must use `docker buildx build --platform linux/<arch>`. |
| Container killed / `OOMKilled` (Micro) | Run only one model (`COMPOSE_PROFILES=cnn`), and check `free -h` shows the swapfile. |
| 502 from nginx | That service isn't running (`docker compose ps`), or it isn't in `COMPOSE_PROFILES`. |
| Site unreachable | Is the Security List open for 80/443? Check `sudo iptables -L INPUT -n --line-numbers`: the ACCEPT rules must sit above the REJECT. |
| `docker compose pull` denied / `unauthorized` | The GHCR package is private: make it public or `docker login ghcr.io` on the VM as the deploy user (section 4). Also check `IMAGE` in `/opt/ml-app/.env` is all lowercase. |
| CI push fails `denied: permission_denied` | The package exists but isn't linked to this repo: Package settings → *Manage Actions access* → add the repo with **Write**. |
| Logs | Each line is one JSON object with `request_id`, `latency_ms` and `model_version`. `X-Request-ID` matches nginx's `$request_id`. |
