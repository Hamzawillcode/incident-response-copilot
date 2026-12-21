# Deployment: Google Cloud

> **Status: ready to deploy, not deployed.** Google Cloud needs a billing account, and setting one up was blocked by a
> payment problem. With a billing account in place, one command deploys everything: `deploy/gcp/deploy.sh up`.
> `deploy/gcp/deploy.sh plan` prints every step without needing an account, and CI tests that plan. The command has
> never run against Google Cloud itself, so expect small fixes on the first run.
>
> **Practice run:** the same container and fix service ran on a Mac against the local shop, with Cloud Run's settings.
> A real fault went from alert to diagnosis, approval by a person, rollback and a confirmed recovery (D-704).

Contents: [1. The idea](#1-the-idea) · [2. Why two places](#2-why-two-places) · [3. Security](#3-security)
· [4. Before you start](#4-before-you-start) · [5. Deploy](#5-deploy) · [6. Check that it works](#6-check-that-it-works)
· [7. Daily use](#7-daily-use) · [8. Cost](#8-cost) · [9. What comes next](#9-what-comes-next)
· [10. Known gaps](#10-known-gaps)

## 1. The idea

The copilot runs on **Cloud Run**. The demo shop, which the copilot watches, runs on one virtual machine (VM).

```
 you (browser, Google login)
   |  approve or reject
   v
+------------------- Cloud Run: copilot -------------------+        +-- Gemini API --+
|  web page + agent team                                   | -----> |  the model     |
|  (triage, knowledge, diagnosis, reviewer, action)        |        +----------------+
+----------------------------------------------------------+
   ^ alert                 | reads metrics, logs, traces     | approved fix
   |                       v  (private network)              v
+--|------------------ VM: copilot-vm ------------------------|----------------+
|  detector            Prometheus, OpenSearch, Jaeger      fix service          |
|                      Postgres: incidents, runbooks         |                  |
|                      demo shop, about 25 containers  <-----+                  |
+-------------------------------------------------------------------------------+
```

One incident, step by step:

1. The **detector** on the VM sees too many errors and sends an alert to Cloud Run.
2. Cloud Run starts a container. The **agent team** investigates through the private network.
3. The proposed fix is saved in Postgres and **nothing is changed**. The container may stop now.
4. A person opens the page, reads the evidence, and approves or rejects.
5. After an approval, Cloud Run sends the fix to the **fix service** on the VM, which applies it.
6. The person clicks "Check recovery". If the errors are gone, the incident is resolved.

| Part | Google Cloud service | Code |
|---|---|---|
| Web page and agents | Cloud Run | [service/app.py](service/app.py), [Dockerfile](Dockerfile) |
| Fix service | on the VM | [service/fixes.py](service/fixes.py) |
| Detector | on the VM | [detector/watcher.py](detector/watcher.py) `--webhook` |
| Shop and databases | Compute Engine VM | [deploy/gcp/vm-setup.sh](deploy/gcp/vm-setup.sh) |
| Passwords and keys | Secret Manager | created by [deploy/gcp/deploy.sh](deploy/gcp/deploy.sh) |

## 2. Why two places

**The copilot fits Cloud Run.** It only works when there is an incident, so it can cost nothing the rest of the time.
It keeps no state in memory: a fix proposed by one container can be approved hours later in another one.

**The shop does not.** It is about 25 containers that talk to each other all day, including Kafka and databases. The
detector also has to run all the time.

**The fix service exists because of this split.** On a laptop, the fix tools edit a file and call `docker restart`.
Cloud Run can do neither, so it asks a small service next to the shop. The agents, their prompts and their approval
rules are the same code in both setups, so the evaluation results apply to both.

## 3. Security

| Risk | Protection |
|---|---|
| A stranger opens the page | Cloud Run accepts only signed-in Google accounts that were given access |
| The detector approves a fix by itself | Decisions from service accounts are refused. Only a person can decide |
| Another website submits the approval form | The form is accepted only from the copilot's own page |
| Someone calls the fix service directly | Firewall (private network only), a secret token, and a check in Postgres that a person approved exactly this action. It works once |
| Text from logs or the model contains code | Everything is escaped, and the page forbids scripts |
| A key leaks with the code | Keys are in Secret Manager. Only files that git would commit are uploaded, and the script stops if `.env` is among them |
| One account can do too much | Three service accounts. The VM's and Cloud Run's can read three secrets and have no other project role |

## 4. Before you start

1. **A Google Cloud account with billing.** New customers can use the [free trial](https://cloud.google.com/free):
   $300 of credit for 90 days. It asks for a card, but does not charge it unless you upgrade to a paid account.
2. **A new project, separate from the one your Gemini key belongs to.** Switching on billing in the key's project
   moves the key to the paid tier. In a separate project the key stays on the free tier.
3. **The `gcloud` tool**, signed in:
   ```bash
   brew install --cask gcloud-cli
   gcloud auth login
   gcloud projects create <new-project-id>
   gcloud config set project <new-project-id>
   ```
   Then link the billing account to the project in the Cloud Console (Billing > Link a billing account).
4. **A local `.env` with `GOOGLE_API_KEY`.** The script copies the key to Secret Manager without printing it.

## 5. Deploy

```bash
deploy/gcp/deploy.sh plan        # optional: print every step, create nothing
deploy/gcp/deploy.sh up          # create everything
```

The script can be run again if something fails: parts that already exist are kept. In order, it creates:

1. the secrets: the Gemini key, a new random database password, and a new random token for the fix service;
2. three service accounts, for the VM, for Cloud Run and for the build;
3. a private network with two firewall rules: SSH through Google's login, and the shop's data for the private network;
4. the VM, with the shop, the databases, the detector and the fix service;
5. the copilot's image, built by Cloud Build from the [Dockerfile](Dockerfile), and the Cloud Run service.

At the end it tells the detector the address of the Cloud Run service. The first run downloads about 4 GB of
container images to the VM.

Settings can be changed with environment variables, for example
`MODEL=gemini-2.5-flash LLM_RPM=5 deploy/gcp/deploy.sh up`.

## 6. Check that it works

Wait about 15 minutes after the first start, so there is enough normal traffic to compare with.

1. **Is everything connected?**
   ```bash
   deploy/gcp/deploy.sh status
   ```
   The last line should show `"status":"ok"` and `ok` for metrics, logs, traces, database and fix service.

2. **Open the copilot's page** and keep this terminal open:
   ```bash
   deploy/gcp/deploy.sh open          # http://localhost:8090
   ```
   The page is private, so `gcloud` connects to it with your Google login. If it asks to install the
   `cloud-run-proxy` component, accept.

3. **Run one fire drill.** In a second terminal, open a shell on the VM with `deploy/gcp/deploy.sh ssh`, then make
   half of the payments fail:
   ```bash
   sudo -u copilot sed -i '/"paymentFailure"/,/"defaultVariant"/ s/"defaultVariant": "off"/"defaultVariant": "50%"/' \
     /opt/copilot/opentelemetry-demo/src/flagd/demo.flagd.json
   sudo journalctl -u copilot-detector -f        # watch the detector; an alert takes a few minutes
   ```

4. **Decide.** The incident appears on the page as "Waiting for your decision". Read the evidence, approve, wait about
   5 minutes, and click "Check recovery".

The deployment is good when the incident names `payment` as the root cause, nothing changed before the approval, and
the incident ends as "Resolved". Save screenshots of the page: they are the proof for a README or an interview.

## 7. Daily use

| Task | Command |
|---|---|
| Put new code in the cloud | `deploy/gcp/deploy.sh update` |
| Stop the VM when nobody needs it | `deploy/gcp/deploy.sh stop` (Cloud Run costs nothing while idle) |
| Start it again | `deploy/gcp/deploy.sh start` |
| See the shop and the traces | `deploy/gcp/deploy.sh tunnel` |
| Read the agents' log | `gcloud run services logs read copilot --region us-central1` |
| Read the detector's log | on the VM: `sudo journalctl -u copilot-detector -n 100` |
| See every change to the shop | on the VM: `/opt/copilot/runs/actions/audit.jsonl` |
| Delete everything | `deploy/gcp/deploy.sh down` (asks first; the incidents on the VM are lost) |

**If an update breaks something:** check out the last good commit and run `deploy/gcp/deploy.sh update` again.
Incidents and the knowledge base live in a Docker volume and are not touched by an update.

## 8. Cost

Approximate prices for `us-central1`, December 2026. Check them in the
[pricing calculator](https://cloud.google.com/products/calculator) before deploying.

| Item | Running all the time | Running 4 hours a day |
|---|---|---|
| Cloud Run | close to zero | close to zero |
| VM, `e2-standard-4` (about $0.134 an hour) | about $98 a month | about $16 a month |
| Disk, 50 GB (billed even when stopped) | about $5 a month | about $5 a month |
| Public IP, used only for outgoing traffic | about $4 a month | less than $1 a month |
| Secret Manager, builds, image storage | close to zero | close to zero |

Cloud Run's [free tier](https://cloud.google.com/run/pricing) includes 180,000 CPU-seconds a month. An investigation of
two minutes uses about 120, so hundreds of incidents a month stay free.

The VM would use up the $300 trial credit in about three months, so **stop it when it is not needed** and set a budget
alert in the Cloud Console (Billing > Budgets & alerts). Gemini is separate: the trial credit does not pay for it on
accounts opened since 16 November 2026.

## 9. What comes next

1. **Watch it for a week.** Count the detector's alerts: how many were real, and how many were noise?
2. **Move Postgres to Cloud SQL**, which brings automatic backups.
3. **Tell people about alerts** in Slack or by email. Today someone has to look at the page.
4. **Deploy from GitHub Actions** after the tests and the evaluation gate pass.
5. **Evaluate again with a paid Gemini quota**, several runs per fault, for tighter confidence intervals.
6. **Detector version 2:** learn each service's normal range, so that slow services raise an alert too.

## 10. Known gaps

- **One VM means one point of failure.** Fine for a demonstration, not for production.
- **The shop's telemetry is temporary.** Recreating the containers deletes metrics, logs and traces. Incidents and the
  knowledge base are kept in Postgres.
- **One investigation at a time.** A second alert during an investigation is refused. The detector waits an hour
  between alerts (`--cooldown 3600`) to protect the daily Gemini quota.
- **If Cloud Run stops a container in the middle of an investigation**, that incident stays "Investigating". Nothing is
  changed, and a new investigation can be started from the page.
- **The command-line flow's recovery check waits for clients** such as the load generator, which have no error
  ratio, so it reports "not recovered". The web service skips them; the fix moves into the shared code with the next
  evaluation run (D-704).
