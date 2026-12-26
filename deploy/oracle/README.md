# Moving the API from Render to an Oracle Cloud Always Free VM

Written 2026-12-17. For the owner (not a sysadmin): every step says what to click and what to type.
Things marked **(unverified)** are from memory or community reports, not from official docs, so check them as you go.
The Oracle website changes its menus now and then; if a label differs a little, look for the closest one.

**What you end up with**

```
in-game script / dashboard  --HTTPS-->  Caddy (port 443, free HTTPS certificate)
                                          --> gunicorn running the Flask app (127.0.0.1:8000, not reachable from outside)
                                                --> Supabase Postgres (Seoul)
```

The database stays on Supabase. The VM holds only the code and your two secrets, so if the VM is ever lost you
rebuild it by repeating this guide (about 20 minutes). Your data is not on it.

**Files in this folder**

| File | What it is |
| --- | --- |
| `README.md` | This guide |
| `setup.sh` | Run once on the VM (safe to run again). Installs everything and starts the API |
| `deploy.sh` | Run on the VM to update to the newest code, or roll back. Installed as `sudo gtnh-deploy` |
| `requirements.recommended.txt` | Suggested package versions with known vulnerabilities fixed. **Not applied**; see section 13 |
| `.gitattributes` | Keeps the scripts' Linux line endings |

## Contents

1. [Before you start](#1-before-you-start)
2. [Create the Oracle account](#2-create-the-oracle-account)
3. [Create an SSH key on your PC](#3-create-an-ssh-key-on-your-pc)
4. [Create the VM](#4-create-the-vm)
5. [Open ports 80 and 443 in Oracle's network](#5-open-ports-80-and-443-in-oracles-network)
6. [Get a free hostname (DuckDNS)](#6-get-a-free-hostname-duckdns)
7. [Log in to the VM and put the secrets on it](#7-log-in-to-the-vm-and-put-the-secrets-on-it)
8. [Run the setup script](#8-run-the-setup-script)
9. [Check it from your PC](#9-check-it-from-your-pc)
10. [Test that the game can reach the new host (before the cut-over)](#10-test-that-the-game-can-reach-the-new-host)
11. [Cut-over: dashboard, then the game](#11-cut-over-dashboard-then-the-game)
12. [Undo the cut-over](#12-undo-the-cut-over)
13. [Day-to-day: logs, restart, update, roll back, reboot](#13-day-to-day)
14. [Oracle may reclaim an idle VM](#14-oracle-may-reclaim-an-idle-vm)
15. [Why these choices, and what is verified](#15-why-these-choices)
16. [If something goes wrong](#16-if-something-goes-wrong)
17. [Optional: a desktop and remote desktop (RDP)](#17-optional-a-desktop-and-remote-desktop-rdp)
18. [Installing on a machine that also runs other things (e.g. the Minecraft server)](#18-installing-on-a-machine-that-also-runs-other-things)

---

## 1. Before you start

> **Installing on an existing machine that also runs other things (for example a friend's Ubuntu machine with the Minecraft server on it)** instead of creating an Oracle VM?
> Read [section 18](#18-installing-on-a-machine-that-also-runs-other-things) first: it replaces sections 2 to 5 and uses `setup.sh --shared-host`.

You need:

- A **credit or debit card** to sign up. Oracle asks for one to verify you are a person, even for Always Free
  (it normally places a small temporary hold, not a charge; **unverified**, Oracle's sign-up page says what it does).
  Nothing in this guide needs you to pay, but see [section 14](#14-oracle-may-reclaim-an-idle-vm) for a card decision you will have to make.
- Windows 10 with PowerShell. Check that the built-in SSH tools exist. Open PowerShell and type:
  ```powershell
  ssh -V
  ```
  It should print a version. If it says the command is not found: Settings -> Apps -> Optional features ->
  Add a feature -> **OpenSSH Client** -> Install.
- Your Render dashboard open in a browser (you will copy two values from it: `DATABASE_URL` and `UPDATE_API_KEY`).
- **Push `main` first (Claude will do this with your approval).** The latest code **and this folder (`deploy/oracle/`)** must be on GitHub `main` before you run the setup script:
  the server downloads the code from GitHub, not from your PC, and `deploy.sh`, `gtnh-deploy` and the recommended package list in section 13 are read from that download.
  Pushing `main` may also trigger a deploy on Render (which is suspended); that is expected.

Rules for the whole guide:

- **Never paste `DATABASE_URL` or `UPDATE_API_KEY` into a chat, an email, a screenshot, or a command line.**
  Step 7 shows how to type them so they are not saved in the shell history.
- `<LIKE-THIS>` means "replace with your own value, without the angle brackets".

## 2. Create the Oracle account

1. Go to <https://signup.cloud.oracle.com/> and fill in the form.
2. **Home Region: choose `Japan East (Tokyo)`.** **This choice is permanent for the account, and Always Free VMs must be created in the home region**
   (Oracle's Always Free page: "You must create the Always Free compute instances in your home region"), so you cannot pick another region later for free resources.
   Why Tokyo: the database is Supabase in Seoul. Every API request makes a few database round trips, and the app's connection check (`pool_pre_ping`) adds one more,
   so the distance between the VM and Seoul adds up on every request, a little at a time. Of the two regions the owner considered, Tokyo is closer to Seoul than Singapore is.
   - Rough round-trip times Seoul to Tokyo about 30-40 ms and Seoul to Singapore about 70-90 ms: **approximate, from general knowledge, not measured or sourced**.
     If a request makes about 4 round trips (an assumption, not counted), that is roughly 150 ms versus 350 ms of waiting per uncached request. It is not dramatic, but it is free to choose well now.
   - **Japan Central (Osaka)** is an equal alternative to Tokyo (also Japan; I did not compare its latency to Seoul).
   - **Singapore** is fine and works the same way; it is only slower per database round trip.
   - Whatever you pick, use the same region in the console later (top right shows the region name).
3. Finish the sign-up (email verification, card verification). Wait for the "your account is ready" email, then sign in
   at <https://cloud.oracle.com/>.
4. **Check that Always Free shapes are offered in your home region.** What is known:
   - Oracle's docs name one exclusion for Ampere A1 instances: South Korea North (Chuncheon). It does not apply to Tokyo, Osaka or Singapore.
   - I could not find an official list that says "this region offers `VM.Standard.E2.1.Micro`". So test it:
     in step 4 below, when you click **Change shape**, the shape `VM.Standard.E2.1.Micro` must appear with an
     **Always Free-eligible** label. If you see it, the region works. If you do not, stop and tell Claude before doing anything else.
   - Capacity (whether a new VM can actually be created right now) varies by region and over time, for the A1 especially. I have not verified capacity in any region; if A1 says "Out of capacity", use the E2 Micro as this guide's fallback.

## 3. Create an SSH key on your PC

SSH is how you log in to the VM. The key is a pair of files: a private one (stays on your PC, never share it) and a public one (goes to Oracle).

In PowerShell:

```powershell
mkdir $env:USERPROFILE\.ssh -Force
ssh-keygen -t ed25519 -f $env:USERPROFILE\.ssh\oracle_gtnh -C gtnh-oracle
```

It asks for a passphrase. Pressing Enter twice means no passphrase (simplest); a passphrase is safer if your PC is shared.

Show the public key (this one is safe to copy):

```powershell
Get-Content $env:USERPROFILE\.ssh\oracle_gtnh.pub
```

It is one line starting with `ssh-ed25519`. Leave the window open; you will copy that line in the next step.

## 4. Create the VM

1. In the Oracle console: click the menu (three lines, top left) -> **Compute** -> **Instances** -> **Create instance**.
2. **Name:** `gtnh-api`.
3. **Image and shape** -> **Edit**:
   - **Image:** click **Change image** -> **Ubuntu** -> **Canonical Ubuntu 24.04** -> Select image.
     It must be 24.04, not 22.04: the app needs Python 3.11 or newer (it uses `datetime.UTC`) and 22.04 has Python 3.10.
     Do not pick the "Minimal" variant.
   - **Shape:** click **Change shape** -> **Virtual machine** -> **Specialty and previous generation** (or **AMD**,
     depending on the console version) -> tick **VM.Standard.E2.1.Micro** (1 GB RAM, label Always Free-eligible) -> Select shape.
   - **If you want a desktop with remote desktop (RDP, section 17), choose this one instead:** **Ampere** -> `VM.Standard.A1.Flex`, for example 2 OCPU and 12 GB (Oracle's Always Free page
     gives 2 OCPU / 12 GB as the Always Free total). It often says "Out of capacity"; if it does, try again later. **Decide now**: I believe a VM cannot be changed from the AMD Micro to
     an Arm Ampere shape afterwards (unverified), so moving later means building a new VM with this guide (about 20 minutes, new IP).
     For the API alone, the E2 Micro is enough. `setup.sh` adapts its settings to the RAM it finds (section 15).
4. **Networking:** leave the defaults (create a new virtual cloud network, create a new public subnet) and make sure
   **Automatically assign public IPv4 address** is on.
5. **Add SSH keys:** choose **Paste public keys** and paste the single `ssh-ed25519 ...` line from step 3.
6. **Boot volume:** leave the default (about 47 GB, free).
7. Click **Create**. Wait until the status turns green **RUNNING** (a minute or two).
   If it says **Out of host capacity**, try again later; the E2 Micro is usually available but not guaranteed.
8. On the instance page, copy the **Public IP address** (looks like `152.x.x.x`). You need it in the next steps.

## 5. Open ports 80 and 443 in Oracle's network

Two separate doors must be opened: this one (Oracle's network) and the VM's own firewall (done for you by `setup.sh`).
Opening only one gives "connection timed out".

1. On the instance page, under **Primary VNIC**, click the **Subnet** link (`subnet-...`).
2. Click the **Default Security List for vcn-...**.
3. **Security rules** tab -> **Add Ingress Rules**:
   - Source type: CIDR, **Source CIDR: `0.0.0.0/0`**
   - IP protocol: **TCP**
   - Source port range: leave empty
   - **Destination port range: `80`**
   - Add.
4. Do it again with destination port **`443`**.
   (Rules for port 22 already exist; leave them alone, you need them to log in.)

Port 80 is only used so Caddy can prove to Let's Encrypt that the hostname is yours, and to redirect `http://` to `https://`.

## 6. Get a free hostname (DuckDNS)

HTTPS needs a name, not a bare IP, because the dashboard on Vercel is served over HTTPS and the browser blocks it
from talking to plain `http://`.

**Why DuckDNS:** free, no card, and `duckdns.org` is on the Public Suffix List (I checked the live list on 2026-12-17: it
contains the line `duckdns.org`). Let's Encrypt applies its limits per "registered domain", worked out with that list
(Let's Encrypt docs: up to 50 certificates per registered domain per 7 days). Because DuckDNS is on the list,
`yourname.duckdns.org` counts as its own registered domain, so other DuckDNS users' certificates do not eat your limit.
A name under a service that is not on the list would share one limit among all its users.
I also looked for `sslip.io` and `nip.io` (free names that embed the IP) in the same list and did not find them, so they
would share limits; they are only a fallback.

Steps:

1. Go to <https://www.duckdns.org/> and sign in (it offers GitHub, Google and others).
2. In the **domains** box type a name (for example `gtnh-yourname`) and click **add domain**.
3. In the row for that domain, put the **Oracle public IP** from step 4 into the **current ip** box and click **update ip**.
4. Your hostname is now `gtnh-yourname.duckdns.org`. DuckDNS also shows a **token** at the top of the page. It is a
   secret; you do not need it unless you want to script IP updates. Do not share it.
5. Check from PowerShell (it can take a minute):
   ```powershell
   nslookup gtnh-yourname.duckdns.org
   ```
   The "Address" in the answer must be your Oracle IP.

The IP stays the same as long as the VM exists. If you ever rebuild the VM, it gets a new IP: repeat step 3 here.

## 7. Log in to the VM and put the secrets on it

### 7a. Log in

```powershell
ssh -i $env:USERPROFILE\.ssh\oracle_gtnh ubuntu@<ORACLE-PUBLIC-IP>
```

The first time it asks "Are you sure you want to continue connecting?" - type `yes`. The prompt changes to
`ubuntu@gtnh-api:~$`. You are now typing on the server. `exit` logs out.

### 7b. Copy the two values from Render

In the Render dashboard open your service -> **Environment**. You need `DATABASE_URL` and `UPDATE_API_KEY`.
(If Render's page refuses to show them for a suspended service, tell Claude. The key must be the **same** one that is in your
in-game key file, otherwise the game's writes get 401. If you only have the key from the game, use that.)

### 7c. Which kind of database address do you have?

Supabase has two kinds, and one does not work from Oracle:

| Kind | Looks like | Works from the VM? |
| --- | --- | --- |
| Direct connection | host `db.<something>.supabase.co` | **No.** It is IPv6 only on the free plan (Supabase docs), and an Oracle VM normally has no IPv6 |
| Session pooler (Supavisor) | host `aws-N-<region>.pooler.supabase.com`, port 5432, user `postgres.<project-ref>` | **Yes.** The pooler is IPv4 (Supabase docs) |

Take Render's `DATABASE_URL` and look at the part after the `@`. If the host is `aws-...pooler.supabase.com`, use it exactly as it is.
If it is `db....supabase.co`, build the pooler string instead: in Supabase click **Connect** at the top of the project -> **Session pooler**
and copy that string, replace the `[YOUR-PASSWORD]` placeholder with your database password, and change the very beginning from
`postgresql://` to **`postgresql+psycopg://`** (the app uses the psycopg 3 driver, so it must start exactly like that). Keep port **5432** (session mode).
If a password contains characters like `@ : / #`, it must be written URL-encoded (`@` as `%40`), the same as in Render.

### 7d. Create the secrets file without leaving the secrets in your history

Anything you type after the `$` prompt is saved in `~/.bash_history`. So the secrets are typed **inside the nano editor**, never on a command line
(never `echo KEY=...`, never `export KEY=...`). First create an empty file that only root can read:

```bash
sudo mkdir -p /etc/gtnh
sudo install -m 600 -o root -g root /dev/null /etc/gtnh/gtnh.env
sudo nano /etc/gtnh/gtnh.env
```

In nano type exactly two lines (no quotes, no spaces around `=`). To paste, right-click in the PowerShell window:

```
DATABASE_URL=<paste the postgresql+psycopg://... string>
UPDATE_API_KEY=<paste the key>
```

**Optional settings** go in the same file, one per line. Restart afterwards (`sudo systemctl restart gtnh`).

| Name | What it does |
| --- | --- |
| `CONTROL_API_KEY` | Password for craft request / cancel in the dashboard. A secret: 64 random characters, **not** the same as `UPDATE_API_KEY`. Unset or under 32 characters: request and cancel are switched off |
| `TRUST_PROXY` | Set to `1` here: Caddy is in front, and without it the login lockout counts everyone as one address. Leave it unset when the app is not behind your own proxy |
| `CONTROL_ORIGINS` | Comma-separated web origins allowed to log in and send commands. Default: the Vercel dashboard and `http://localhost:5173` |
| `MAX_REQUEST_AMOUNT` | Largest amount one request may ask for. Unset (2026-12-25): no cap of your own; the limit is then 9,007,199,254,740,991 (2^53-1) with an in-game script that reports it, and 2,147,483,647 with an older script |

To make a key without it landing in your shell history, run `python3 -c "import secrets; print(secrets.token_urlsafe(48))"`, paste the output into the file in nano and into your password manager, then `clear`.

Before deploying the version with request / cancel, run the database change in `docs/db-changes.md` ("Pending").

Save with **Ctrl+O**, **Enter**, leave with **Ctrl+X**. Then check, without printing the secrets:

```bash
# permissions: must start with -rw-------
sudo ls -l /etc/gtnh/gtnh.env

# which host kind, without the password. 1 on the first line = pooler (good); 1 on the second = direct (must fix)
sudo grep -c -E '@aws-[0-9]+-[a-z0-9-]+\.pooler\.supabase\.com' /etc/gtnh/gtnh.env
sudo grep -c -E '@db\.[a-z0-9]+\.supabase\.co' /etc/gtnh/gtnh.env

# scheme and host only (user and password hidden)
sudo sed -E -n 's#^(DATABASE_URL=[^:]*://)[^@]*@([^/?]*).*#\1***@\2#p' /etc/gtnh/gtnh.env
```

`setup.sh` repeats these checks and refuses to continue if the file is missing, empty, in the wrong format or points at the direct host.
Also keep a copy of both values in your password manager: if you ever rebuild the VM you need them again.

## 8. Run the setup script

On your **PC** (open a second PowerShell window, from the project folder), copy the two scripts to the VM:

```powershell
cd C:\Users\User\Desktop\Project\GTNH-Status-Checker
scp -i $env:USERPROFILE\.ssh\oracle_gtnh deploy\oracle\setup.sh deploy\oracle\deploy.sh ubuntu@<ORACLE-PUBLIC-IP>:~/
```

Back in the **server** window run it with your DuckDNS name and the Oracle public IP (the IP is optional, but with it the script checks that DuckDNS points at this server;
if you leave it out the script asks, and you can press Enter to skip):

```bash
sudo bash ~/setup.sh gtnh-yourname.duckdns.org <ORACLE-PUBLIC-IP>
```

It takes a few minutes. It prints a `==>` line for each stage and stops with a clear `ERROR:` message if something is wrong.
At the end you should see `DNS OK: ...`, `API OK: GET /summary returned 200` and `gtnh: active   caddy: active`.
If it warns that the hostname does not point at this server, fix DuckDNS (step 6) and then run `sudo systemctl restart caddy`.
If the API check fails the script exits with an error (exit status 1) and says which log to read.

It is safe to run again after fixing a problem. **Re-running `setup.sh` never changes the code**: it keeps whatever commit is installed.
New versions are installed only with `sudo gtnh-deploy` (section 13), which can roll back.
`BRANCH` and `REPO_URL` only matter for the very first install (pass them with `sudo env BRANCH=my-branch bash ~/setup.sh <hostname> <ip>`, because plain `sudo` drops variables).
Setup never switches an installed copy to another branch (it warns if you try); to change the branch later use `sudo env BRANCH=my-branch gtnh-deploy`, which warns about the change and remembers the branch after a successful deploy.

What the script does (so nothing is a mystery):

- Installs Python, git, Caddy (from Caddy's official apt repository), and the packages that keep the system patched.
- Creates a 1 GB swap file first (a safety net on a 1 GB machine; if a leftover `/swapfile` is not a real swap file it is replaced).
- Waits up to 5 minutes if Ubuntu is busy updating itself when the script starts (otherwise apt fails with "Could not get lock").
- Creates a user `gtnh` that cannot log in; downloads the code to `/opt/gtnh`; builds a Python environment in `/opt/gtnh-venv`.
- Saves the exact list of installed packages (`pip freeze`) as the baseline of the day (`/var/lib/gtnh-deploy/freeze.setup`). `requirements.txt` has no version numbers, so what gets installed is whatever is newest that day.
- Runs the project's own test suite on the VM with those packages (about 585 checks. It takes about 3 minutes on a fast PC, but on a 1 GB / 1/8-core VM **30 minutes or more is plausible**. It is not hung: a status line is printed every 2 minutes, so do not interrupt it. It runs until it has passed once). It uses a throwaway SQLite file in a temporary folder, **not** Supabase:
  the test script sets its own database address, it is started with an empty environment (`env -i`), and the secrets file is only ever read by systemd, never by a shell. If the suite fails the script stops before starting anything.
  (I checked the part that matters on the dev PC: with a bogus Postgres `DATABASE_URL` set in the environment, the suite still ran on its own SQLite file, 522 checks in 30 seconds, with no connection attempt.)
  Skip it only at your own risk with `sudo env SKIP_TESTS=1 bash ~/setup.sh <hostname> <ip>`.
- Checks the database connection (prints only OK or the error type, never the address).
- Installs the service `gtnh` (gunicorn on 127.0.0.1:8000, restarts itself if it crashes and at boot).
- Opens ports 80 and 443 in the VM's firewall and saves them so they survive a reboot. These are the exact commands, in case you want to do it by hand:
  ```bash
  sudo iptables -I INPUT 1 -p tcp --dport 80  -m conntrack --ctstate NEW -j ACCEPT
  sudo iptables -I INPUT 1 -p tcp --dport 443 -m conntrack --ctstate NEW -j ACCEPT
  sudo netfilter-persistent save
  ```
  (Why: Oracle's Ubuntu images ship iptables rules that end with a REJECT rule, so anything not listed is refused even after the Oracle network
  rules from step 5 allow it. The rules are inserted at the top. `ufw` is not used and should stay off, the two would fight.)
- Writes Caddy's configuration and starts it. Caddy requests the HTTPS certificate by itself once the hostname points at this server (this is its documented "automatic HTTPS"; the exact moment it asks, and the renewal timing, I did not verify) and renews it automatically.
- Turns on automatic security updates (see [section 13](#13-day-to-day)).

## 9. Check it from your PC

In PowerShell use **`curl.exe`**, not `curl` (in PowerShell `curl` is a different command that behaves differently).
Replace `HOST` with your DuckDNS name.

**9.1 It answers over HTTPS** (right after setup it can take up to a minute until Caddy has its certificate; if DuckDNS was wrong when Caddy started, fix it and run `sudo systemctl restart caddy` on the server):

```powershell
curl.exe -i https://HOST/summary
```

Expect `HTTP/1.1 200 OK` or `HTTP/2 200`, then JSON that starts with `{"counts":{"completed_last_hour":` (Flask sorts the keys alphabetically, so `counts` comes first and `"status":"Success"` is in the middle). No certificate warning.
Also check that http redirects: `curl.exe -I http://HOST/summary` should answer with a redirect (3xx, normally `308`; I did not verify the exact number) and a `location: https://...` line.

**9.2 gzip works for readers** (the app only compresses bodies over 500 bytes. `/inventory` is that big once the game has uploaded the inventory; with an empty database it is about 84 bytes and is never gzipped, so this test would pass nothing):

```powershell
curl.exe -s -o NUL -D - -H "Accept-Encoding: gzip" https://HOST/inventory
```
Expect `content-encoding: gzip` and `vary: Accept-Encoding` in the headers. (`/summary` is about 260 bytes, so it is never gzipped; do not use it for this test.)

**9.3 No gzip when the client does not ask** (this is how the game's client behaves):

```powershell
curl.exe -s -o NUL -D - https://HOST/inventory
```
Expect **no** `content-encoding` line. (curl sends no `Accept-Encoding` unless you add `--compressed`.)

**9.4 Never gzip a request that carries the key** (use a dummy value, not your real key):

```powershell
curl.exe -s -o NUL -D - -H "Accept-Encoding: gzip" -H "X-API-Key: dummy" https://HOST/inventory
```
Expect **no** `content-encoding` line.

**9.5 ETag and 304.** Quoting is the trap here: the ETag value contains double quotes, and different PowerShell versions pass them to `curl.exe` differently
(Windows PowerShell 5.1, the blue window that comes with Windows 10, strips them). The way that works in every version is to put the header in a small file and let curl read it with `-H @file`:

```powershell
$u = "https://HOST/summary"
$etag = (curl.exe -s -o NUL -D - $u | Select-String -Pattern '^etag: (.*)$').Matches[0].Groups[1].Value
$etag
$f = Join-Path $env:TEMP "gtnh_inm.txt"
Set-Content -Path $f -Encoding ascii -Value ("If-None-Match: " + $etag)
curl.exe -s -o NUL -D - -H "@$f" $u
Remove-Item $f
```

The second line prints the ETag (it looks like `W/"6c155bb528fdee378e176c963c0"`). The last `curl.exe` must show `HTTP/1.1 304` (or `HTTP/2 304`) and the same `etag:` again.
The first answer should also have had `cache-control: no-cache`. If the ETag line prints nothing, run `curl.exe -s -o NUL -D - $u` and look for the `etag:` line.
(If the data changed between the two calls you get 200 once; repeat.)

I ran exactly this file form on Windows PowerShell 5.1 against a local copy of the app: it returned 304, as did the form with a manually escaped quote (`-H ("If-None-Match: " + $etag.Replace('"','\"'))`),
while the plain form `-H "If-None-Match: $etag"` returned 200 (quotes stripped, no match), which would wrongly look like "ETag does not work".
**PowerShell 7.3 and newer** (the window titled "PowerShell 7", not "Windows PowerShell"; check with `$PSVersionTable.PSVersion`) changed this behaviour: it passes the quotes correctly by itself,
so the manually escaped form would be wrong there. The file form above is the one to use in both. I could only test 5.1 on this machine; 7.3+ is from its documentation, not tried.

The same test **on the server**, where the quoting is simple (do it against the app directly and through Caddy):

```bash
for url in http://127.0.0.1:8000/summary https://HOST/summary; do
  etag=$(curl -s -o /dev/null -D - "$url" | grep -i '^etag:' | cut -d' ' -f2- | tr -d '\r')
  echo "ETag: $etag"
  curl -s -o /dev/null -w "%{http_code}\n" -H "If-None-Match: $etag" "$url"    # expect 304
done
```

**9.6 CORS.** The dashboard's origin is your Vercel address (use your real one):

```powershell
curl.exe -s -o NUL -D - -H "Origin: https://gtnh-status-checker.vercel.app" https://HOST/summary
```
Expect an `access-control-allow-origin:` line. In the app's own test the value was the same origin that was sent (without an `Origin` header it was `*`).
And the browser "preflight" check:

```powershell
curl.exe -s -o NUL -D - -X OPTIONS -H "Origin: https://gtnh-status-checker.vercel.app" -H "Access-Control-Request-Method: POST" -H "Access-Control-Request-Headers: content-type,x-api-key" https://HOST/update-crafts
```
Expect status `200` with an empty body and the lines `access-control-allow-origin` (the origin you sent), `access-control-allow-headers: content-type, x-api-key`
and `access-control-allow-methods` (a list that includes POST).

**9.7 Writes get plain replies and are protected.** Without a key the server must refuse, with a short plain JSON body:

```powershell
curl.exe -i -X POST -H "Content-Type: application/json" -d "{}" https://HOST/update-crafts
```
Expect `401` and `{"message":"Missing or invalid API key.","status":"Error"}` with no `content-encoding`.
(Do not test with your real key from the command line: it would end up in your PowerShell history. The real test is the game itself, in sections 10 and 11.)

## 10. Test that the game can reach the new host

**Do this before the cut-over. Do not change `BASE_URL` in the game until this test passes.**

Why: the in-game computer's internet card makes its web requests from the Java that runs the **Minecraft server**, not from your PC. `curl` working proves nothing about the game.
Older Java 8 builds (roughly before update 8u141; reported, not checked here) do not trust the Let's Encrypt root certificate "ISRG Root X1", so the game's TLS can fail while curl works.
It also depends on which certificate chain Caddy got: from Let's Encrypt, or from the fallback ZeroSSL.

**10a. Note which Java the Minecraft server runs.** On the machine that runs the server, in a terminal using the same Java the server's start script uses, run `java -version`
(or look at the launcher's Java setting). Write the output down. GTNH can run on Java 8 or on Java 17 and newer (the lwjgl3ify setup). For Java 8 the update number is the part after `1.8.0_`
(for example `1.8.0_202`; 141 or higher is what you want).

**10b. See which certificate Caddy is serving.** On the VM:

```bash
echo | openssl s_client -connect HOST:443 -servername HOST 2>/dev/null | grep -E ' (s|i):'
```
The `i:` lines name the issuers (for example Let's Encrypt, or ZeroSSL). Write down the name.

**10c. The in-game test.** On the in-game computer that runs the script (it needs the internet card), type `lua` and press Enter to get the `lua>` prompt, then this one line
(replace `HOST`):

```lua
for c in require("internet").request("https://HOST/summary") do io.write(c) end
```

This is the same `internet.request` call the script's `sendPayload` uses, here as a plain GET (no payload). `/summary` is used because there is no `/health` endpoint.
Leave the prompt with `exit()`.

- **Success:** the line prints the JSON, starting `{"counts":{"completed_last_hour":` and containing `"status":"Success"`.
- **TLS failure** (Java and the certificate disagree): an error that mentions `SSL`, `handshake`, `PKIX path building failed` or `unable to find valid certification path`.
  These are the usual Java wordings; I could not test the exact text in OpenComputers.
- **Any other error** (unknown host, timeout, connection refused, nothing printed): not a Java problem. Go back to section 9 (DNS, ports, Caddy). If the host is refused, OpenComputers
  can also block hosts in its own config file (a blacklist/whitelist for the internet card; not verified here).

**10d. If the test fails with a TLS error, try these in this order, repeating 10c after each:**

1. **Update the server's Java** to a current Java 8 update, or move to the GTNH Java 17+ setup. Restart the Minecraft server. This is the only fix if the failure is a protocol or cipher handshake failure
   (error text such as `handshake_failure`, `no cipher suites in common`, `protocol_version`, or `Received fatal alert`) on a very old Java 8: those are about what the old Java can speak, and importing a certificate (step 2) does not help.
2. **Add ISRG Root X1 to that Java's trust store** (on the machine that runs the Minecraft server, as administrator):
   - Download `https://letsencrypt.org/certs/isrgrootx1.pem` (the address is from memory; if it does not work, find the certificate on <https://letsencrypt.org/certificates/>).
     Its SHA-256 fingerprint is published on that page; compare it with what keytool prints below before you answer `yes`.
   - Find the Java home (the folder that contains `bin\java.exe`, the same Java as in 10a). Make a copy of its `lib\security\cacerts` file first (for Java 8 it is under `jre\lib\security\cacerts`).
   - Java 8: `keytool -importcert -trustcacerts -alias isrgrootx1 -file isrgrootx1.pem -keystore "<JAVA_HOME>\jre\lib\security\cacerts" -storepass changeit`
     (if `<JAVA_HOME>` is a JRE, the path is `<JAVA_HOME>\lib\security\cacerts`).
   - Java 9 and newer: `keytool -importcert -trustcacerts -alias isrgrootx1 -file isrgrootx1.pem -cacerts -storepass changeit`
   - `changeit` is the well-known default password of Java's trust store, not a secret of yours. Restart the Minecraft server. A Java update can replace the file, so redo it then.
3. **Last resort: make Caddy use the other certificate authority, ZeroSSL, instead of Let's Encrypt**, whose certificates chain to a different, older root. Whether that chain is accepted by a
   particular old Java is **unverified** (I did not check, and I did not verify how Caddy chooses between the two authorities by default, or the exact Caddyfile syntax for forcing one). I have not written this Caddyfile change:
   ask Claude, who will check Caddy's docs for the `tls` directive first and tell you what is and is not confirmed.
4. **Absolute last resort, only if you understand the risk: plain `http://` for the game.** Then the game's `X-API-Key` travels **unencrypted across the internet**; anyone on the path can read it
   and write to your database, and you would have to replace the key afterwards. It also needs a separate Caddy setting that I have not written. Prefer 1 to 3.

Only when 10c shows the JSON go on to the cut-over.

## 11. Cut-over: dashboard, then the game

Do these in order. Render is suspended, so there is no "old" server to keep: the order is chosen so that each step can be
checked before the next one, and the previous step is never undone.

**(a) The API is live on Oracle.** Section 9.1 shows `200` from `/summary`, section 10 passed, and `setup.sh` reported `Tests passed ... 'FAILURES: none'`. Nothing else changes until all three are true.
To repeat the test run by hand (same safe way: empty environment, SQLite, no real database):

```bash
cd /opt/gtnh && sudo -u "$(sudo cat /var/lib/gtnh-deploy/app_user)" env -i HOME=/opt/gtnh PATH=/usr/bin:/bin PYTHONDONTWRITEBYTECODE=1 /opt/gtnh-venv/bin/python tests/test_inventory.py | tail -3
```

The last line must be `FAILURES: none`.
Note the data is already there (same Supabase database); until the game points at Oracle, `crafts_updated_at` stays at the time the game last wrote.

**(b) Point the dashboard at it** (Vercel):

1. <https://vercel.com/> -> your dashboard project -> **Settings** -> **Environment Variables**.
2. Add: name **`VITE_API_BASE`**, value **`https://HOST`** (no slash at the end needed, but `https`, and no path). Environments: tick Production
   (and Preview if you use it). Save.
3. **Deployments** tab -> the latest deployment -> menu (three dots) -> **Redeploy**. The value is baked in at build time, so
   changing it without redeploying does nothing.
4. Open the dashboard. In the browser's DevTools (F12) -> Network, requests should go to `HOST`, not `onrender.com`.
   The page should load the existing data (it will show it as old until step c).

**(c) Point the game at it** (only after section 10 passed): open `current_craft_api.lua` in the game's editor and change **only** this line
(line 9 in the repo's copy):

```lua
local BASE_URL = "https://HOST"
```

No slash at the end. Leave the key file and everything else alone. Restart the script in-game. Then on the server watch the writes arrive:

```bash
sudo journalctl -u gtnh -f
```

Within about a minute you should see lines such as `"POST /update-crafts HTTP/1.1" 200`, and on the dashboard the "updated" time moves.
Stop watching with Ctrl+C. If the game reports an error or you see `401`: the key in `/etc/gtnh/gtnh.env` differs from the game's key file.
If the game says it cannot connect or reports a certificate or handshake error, see [section 10](#10-test-that-the-game-can-reach-the-new-host) and the last rows of [section 16](#16-if-something-goes-wrong).

## 12. Undo the cut-over

Your data is not at risk either way: the database is the same Supabase one, and both the dashboard and the game only change *where they send requests*.
Be aware that **Render is suspended, so the old address does not work**. Undoing therefore only helps if Render is running again (or you have another host).

- **Game:** in `current_craft_api.lua` put the old `BASE_URL` line back (or a new host), restart the script. While it points at a server that does not answer, uploads fail and are simply missing for that time.
- **Dashboard:** Vercel -> your project -> **Settings** -> **Environment Variables** -> edit or delete `VITE_API_BASE` -> **Deployments** -> **Redeploy**. If the variable is deleted, the dashboard falls back to
  the `onrender.com` address written in `gtnh-dashboard/src/dashboard/api.ts`. (Alternatively, in the Deployments tab you can usually promote an older deployment back to production; the exact button name may differ.)
- To move to **another host later** (new VM, new hostname) do the same two edits with the new address.

## 13. Day-to-day

All of these are typed on the server (`ssh -i ... ubuntu@<ORACLE-PUBLIC-IP>`). If you set up a desktop (section 17), you can type them in the desktop's terminal instead; it is the same shell.

**Logs** (what the app and gunicorn print; the access lines show every request):

```bash
sudo journalctl -u gtnh -n 100 --no-pager     # last 100 lines
sudo journalctl -u gtnh -f                    # live; Ctrl+C to stop
sudo journalctl -u caddy -n 50 --no-pager     # HTTPS / certificate problems
```

**Status and restart:**

```bash
systemctl status gtnh caddy --no-pager
sudo systemctl restart gtnh
sudo systemctl restart caddy
free -m                                       # memory: look at the "available" column
```

**Deploy a new version** (after you have pushed to GitHub `main`):

```bash
sudo gtnh-deploy
```

It pulls the newest `main`, installs packages, restarts, waits until `/summary` answers 200, and prints the commit that is now running.
`/summary` answers 503 (`Database schema is out of date.`) when a hand-run SQL file has not been run on the database, so such a deploy fails this check. Run the SQL first (`docs/db-changes.md`), then deploy again.
- Before it changes anything it saves the list of installed packages (`pip freeze`). If installing packages fails, it puts the old code back **and reinstalls that saved list**, and does not restart anything.
- **If the new version does not become healthy, the script rolls back by itself**: it puts the previous commit and the previous packages back, restarts, checks again, and tells you plainly whether the old version is running again.
  It still ends with an error, because the deploy you asked for did not happen. Read the log (`sudo journalctl -u gtnh -n 80 --no-pager`) to see why.
- After every successful deploy it saves the package list for that commit (`/var/lib/gtnh-deploy/freeze.<commit>`), so `--rollback` can restore the matching packages too.
- After a successful deploy of the branch tip (not of one chosen commit) it also refreshes its own installed copy (`/usr/local/sbin/gtnh-deploy`) from the repo.
- Only one deploy (or setup) can run at a time; a second one stops with a message.
- If the rollback itself fails, it says `ROLLBACK FAILED` and prints the exact command to try.
- It follows the branch chosen in `setup.sh` (default `main`). For another branch: `sudo env BRANCH=my-branch gtnh-deploy` (plain `sudo` drops the variable).

**Roll back by hand:**

```bash
sudo gtnh-deploy --rollback
```

The script keeps a short history of the commits that ran successfully (`/var/lib/gtnh-deploy/history`). `--rollback` goes back one step in it and removes the commit it left, so running it a second time goes one further back
instead of returning to the bad commit. A specific commit: `sudo gtnh-deploy <commit-hash>`.
A later plain `sudo gtnh-deploy` goes to the newest `main` again, so fix or revert the bad commit on GitHub too.
Rollback only changes code. If a deploy also changed the database structure, that is a separate step (see `docs/db-changes.md`).

### Rolling out large craft amounts (2026-12-25)

No database change and no new setting. Do the steps in this order.

**Pushing `main` also redeploys the Vercel dashboard**, so keep the dashboard change in its own commit and push it last (step 4).

**Optional guard, until the probe passes:** add `MAX_REQUEST_AMOUNT=2147483647` to `/etc/gtnh/gtnh.env`, then `sudo systemctl restart gtnh`. It holds requests at the old limit whatever the script reports. If the setting was already there, note its old value first.

1. **Server.** Push the server commit, then on the server `sudo gtnh-deploy`. With the old script still in-game the limit stays 2,147,483,647. `gtnh-deploy` runs only `tests/test_inventory.py`, so run `tests/test_commands.py` on your PC before pushing (`docs/testing.md`).
2. **Probe, in-game:** `probe/probe_large.lua` (usage and warnings are at the top of the file). **It can start a real craft.** It passes when:
   - both `json decode` lines show `9007199254740991` and `1000000000000000` exactly, and
   - `finalOutput` shows the amount you asked for. A recipe that makes several per craft rounds up to a whole batch, so pick one that makes 1.

   "missing resources" proves nothing: choose another item. If it does not pass, stop here and keep the old script.
3. **Script.** Put the new `current_craft_api.lua` in-game and restart it. Then remove the guard line (or restore its old value) and `sudo systemctl restart gtnh`. After the next craft post (about a minute) the higher limit applies.
4. **Dashboard.** Push the dashboard commit.

**Rolling back**, each part on its own:

- **Dashboard:** in Vercel, promote the previous deployment (or revert the commit and push). The old page stops at 2,147,483,647 by itself.
- **Script:** put the old script back and restart it. From its next post the server is back to 2,147,483,647. A larger request still waiting is refused by the old script ("amount must be..."); nothing wrong is crafted.
- **Server:** `sudo gtnh-deploy --rollback`. The old server limits requests to 2,147,483,647 and reads the stored CPU names correctly (the `{"max_request": N}` element never matches a name, and the next post removes it). The new script and the new dashboard both work with it; the dashboard can then accept a larger number, which the server refuses with a message.
- **Guard only:** to stop large requests without rolling anything back, set `MAX_REQUEST_AMOUNT=2147483647` and restart.
For the craft request / cancel release: put the old script back in-game **first**, then roll back the server, and only then (optionally) undo the SQL.

**Trial-install the recommended package versions** (only when you decide to adopt `requirements.recommended.txt`; nothing in `requirements.txt` changes yet). These versions were never run on the dev PC
(its Python is too old, and gunicorn cannot run on Windows), so test them on the VM first, in a throwaway environment that does not touch the running service:

```bash
python3 -m venv ~/trial && ~/trial/bin/pip install -r /opt/gtnh/deploy/oracle/requirements.recommended.txt
cd /opt/gtnh && PYTHONDONTWRITEBYTECODE=1 ~/trial/bin/python tests/test_inventory.py | tail -5
```

The last line of the test output must say `FAILURES: none`. (This test run uses a throwaway SQLite file, not Supabase. Flask 3 and Werkzeug 3 are major upgrades, so read any failure carefully.) Remove the trial afterwards: `rm -rf ~/trial`.

**Security updates.** `setup.sh` turned on `unattended-upgrades`: Ubuntu installs security patches by itself every day. If a patch
needs a reboot (usually a new kernel), the server reboots at 20:00 UTC (04:00 in GMT+8), and only on days it is needed.
The API and Caddy start again by themselves; the game misses about one upload.
To turn the automatic reboot off, edit `/etc/apt/apt.conf.d/52gtnh-unattended-upgrades`, set `Automatic-Reboot` to `"false"`, and reboot by hand when you see this on login:
`*** System restart required ***`.
Caddy comes from its own repository, which is not part of the automatic security updates. About once a month run:
`sudo apt update && sudo apt upgrade -y -o Dpkg::Options::=--force-confold`.
If apt ever stops to ask about the configuration file `/etc/caddy/Caddyfile`, choose **keep your currently-installed version** (press `N`); the file was written by `setup.sh` and must not be replaced.

**Rebooting safely** (manual):

1. Choose a quiet moment (the game uploads every minute; a reboot costs about one upload). Services are stopped cleanly by the reboot.
2. `sudo reboot`. Your SSH session closes.
3. Wait about 1-2 minutes, log in again, and check: `systemctl is-active gtnh caddy` (both say `active`) and `curl -s -o /dev/null -w '%{http_code}\n' http://127.0.0.1:8000/summary` (prints `200`).
4. Use **Reboot** in the Oracle console only if SSH does not work. **Never click Terminate**: that deletes the VM.

## 14. Oracle may reclaim an idle VM

Oracle's Always Free page says (checked 2026-12-17): idle Always Free compute instances **may be reclaimed**. A VM is "idle" if, during a
7-day period, CPU utilization at the 95th percentile is under 20% **and** network utilization is under 20% (and, for A1 shapes only, memory under 20%).

What that means here, honestly: this API is a light service that gets a request about once a minute from the game plus the dashboard. By these numbers it will
very likely count as idle, so it can be reclaimed (stopped or deleted). "May" means Oracle does not promise either way. I cannot tell you the odds.

**If you run a desktop (section 17), facts only.** The rule above (fetched 2026-12-17) needs all three to be under 20%: CPU p95, network, and (A1 only) memory. The page does not say what the percentages are relative to or how they are measured.
On the E2 Micro the memory criterion does not apply, so a desktop's memory use does not enter the rule there; an RDP session adds CPU and network only while someone is connected. On an A1 the memory criterion does apply: with 12 GB, 20% would be about 2.4 GB if it is measured against total memory (unverified, Oracle does not define it).
The API with Caddy is probably a few hundred MB and an open XFCE session some hundreds more (my estimates, unmeasured), so I cannot tell which side of 20% it lands on. This is a description of the rule, not advice: I would not size the VM or leave sessions open for that purpose, and nothing in the rule has been confirmed to protect the VM.

What you can do:

- **Accept the risk and keep it recoverable.** The data lives on Supabase; the VM can be rebuilt from this guide in about 20 minutes (new IP, so update DuckDNS, and
  the dashboard and game URL keep working because they use the hostname). Keep both secrets in your password manager.
  Set a reminder to check the dashboard now and then; the "updated" time shows if writes stopped.
- **Upgrade the account to Pay As You Go.** Oracle's docs say Oracle does not charge for Always Free resources after you upgrade and only charges for use
  above the Always Free limits. It needs a card on file, and **it is your decision**. Be aware: the docs page does not say that an upgraded account is exempt from idle
  reclamation. That is widely reported by users but **unverified**; I could not confirm it in Oracle's docs. If you upgrade, also create a **budget alert** (Billing & Cost
  Management -> Budgets, for example 1 USD) so any accidental charge shows up quickly, and keep the VM shape on the Always Free one.
- **Do not add artificial load** (busy loops, CPU burners) to dodge the rule. It is against the spirit of Always Free, can get the account terminated, and it also makes the API slower.

## 15. Why these choices

**Region Japan East (Tokyo), chosen by the owner's shortlist of Japan or Singapore.** The database is in Seoul; Tokyo should have the lower round-trip time of the two (about 30-40 ms versus 70-90 ms for Singapore, approximate and unverified). Permanent choice.

**Shape `VM.Standard.E2.1.Micro`.** From Oracle's docs: 1/8 OCPU baseline (it can burst higher), 1 GB RAM, up to 50 Mbps, up to two per tenancy.
A1.Flex is more powerful but capacity is often unavailable, and Oracle documents that it cannot be created in Chuncheon (no other region is named).

**Ubuntu 24.04.** Ships Python 3.12; the app uses `datetime.UTC` (Python 3.11+). 22.04 has 3.10 and would crash at import.

**`libpq5`.** `requirements.txt` lists `psycopg` (not `psycopg[binary]`), which needs the system library `libpq`. `setup.sh` installs it.

**gunicorn: 2 workers x 4 threads (`--workers 2 --threads 4`).** Same as what runs on Render today, so behaviour is what the tests and your usage already saw. Reasoning for 1 GB:
- Each worker is a full copy of the Flask + SQLAlchemy app. My estimate is roughly 70-120 MB per worker; **this was not measured on the VM**. Two workers are about 250 MB.
  Caddy is about 30-50 MB, Ubuntu itself 200-300 MB. That leaves a comfortable margin on 1 GB, plus the swap file.
  Three or more workers would not add speed anyway: the CPU share is 1/8 of a core, and most request time is spent waiting for the database.
- Threads (4 per worker) let one worker serve several requests while others wait on Supabase; a threaded worker costs far less memory than another process.
- Two workers rather than one: a long request (an inventory chunk insert) does not block dashboard reads, and one worker can restart without a gap.
- The app keeps small in-memory caches (sparklines, changes, drops) **per worker**. With 2 workers, each is computed up to twice. That is fine, and the caches are small. Note that
  this means two refreshes of the same page can hit different workers, which is normal and not a bug.
- `--timeout 60` (gunicorn's default is 30) gives slow database moments some room; the unit has `MemoryMax=650M` so a runaway process is restarted by systemd instead of freezing the whole VM.
- **The numbers scale with RAM.** `setup.sh` reads the machine's memory: under 1.5 GB it uses 2 workers and a 650 MB cap (above); 1.5 to 6 GB: 3 workers, 1500 MB cap; 6 GB or more (for example the 12 GB A1): 4 workers, 3000 MB cap. Threads stay at 4. The load is small, so extra workers mostly cost memory; the bigger numbers are headroom, not a need.
  To choose your own: `sudo env GUNICORN_WORKERS=3 GUNICORN_MEMORY_MAX=1G bash ~/setup.sh <hostname> <ip>` (safe to re-run; it does not move the code; it rewrites the service file and restarts the API).
- To measure on the real VM after a day: `systemctl status gtnh` (shows memory), `free -m`. If "available" memory stays above about 300 MB all is fine.

**Caddy, not nginx.** Automatic HTTPS certificates and renewal with a four-line config. Caddy is configured so that:
- there is no `encode` directive, so Caddy never compresses; the app does its own selective gzip (never for requests with `X-API-Key`);
- `transport http { compression off }`: by default Caddy adds `Accept-Encoding: gzip` to requests that had none, which would make the app compress
  for clients that did not ask. With it off, the app sees exactly what the client sent;
- response headers (`ETag`, `Cache-Control`, `Vary`, `Content-Encoding`, `Access-Control-*`) are not rewritten: no `header_down` or similar is configured, and Caddy's reverse_proxy page I read does not mention touching them (unverified; section 9 tests it);
- HTTP/3 is switched off (it would need UDP 443, which is not opened) - fewer moving parts.
Section 9 tests these claims end to end; the tests are what to trust, not this paragraph.

**Secrets file `/etc/gtnh/gtnh.env`, mode 0600, owner root.** Only root can read it; systemd (running as root) reads it and passes the values to the service, which runs as the unprivileged user `gtnh`. They are not in the repo, not in the unit file,
not on any command line, and `setup.sh` never prints them.

**Verified on 2026-12-17 (I fetched these pages; each fact is only what that page says):**
- Idle rule (7 days; CPU p95 under 20%, network under 20%, memory under 20% for A1 only), E2 Micro (1/8 OCPU, 1 GB, 50 Mbps, two per tenancy), A1 sizes, Always Free instances must be in the home region,
  the A1 exclusion names Chuncheon, Always Free resources are not charged after upgrading to Pay As You Go:
  <https://docs.oracle.com/en-us/iaas/Content/FreeTier/freetier_topic-Always_Free_Resources.htm> (that page does not say whether an upgraded account is exempt from idle reclamation).
- Supabase direct connection is IPv6 on the free plan, the shared pooler is IPv4, port 5432 = session mode, 6543 = transaction mode, pooler user is `postgres.[PROJECT-REF]`:
  <https://supabase.com/docs/guides/database/connecting-to-postgres>
- `duckdns.org` is listed in the Public Suffix List (line `duckdns.org` in the file): <https://publicsuffix.org/list/public_suffix_list.dat>; and `sslip.io`/`nip.io` are not in it.
- Let's Encrypt uses the Public Suffix List to find the registered domain; 50 certificates per registered domain per 7 days: <https://letsencrypt.org/docs/rate-limits/>
- Caddy apt install commands: <https://caddyserver.com/docs/install>; `servers { protocols }` and `email`, and HTTP to HTTPS redirect by default: <https://caddyserver.com/docs/caddyfile/options>;
  `reverse_proxy` passes request headers through, adds `Accept-Encoding: gzip` upstream when the client sent none unless transport `compression off`: <https://caddyserver.com/docs/caddyfile/directives/reverse_proxy>;
  `encode` does not re-encode a response that already has a `Content-Encoding`: <https://caddyserver.com/docs/caddyfile/directives/encode>
- Package versions and their vulnerability lists: <https://pypi.org/pypi/gunicorn/json> and the same URL for the other packages (and `pip index versions` for SQLAlchemy), 2026-12-17.
- App behaviour (JSON key order, ETag/304, CORS headers, 401 body, gzip rules) was checked on the dev PC with Flask's test client, not through Caddy.

**Unverified (from memory, reports, or only reasoned):**
- That your home region offers `VM.Standard.E2.1.Micro` and Ubuntu 24.04 for it (you check this in step 2/4), and that it has capacity for any shape; the latency figures between Seoul and Tokyo/Singapore.
- The card hold at sign-up; that Pay As You Go prevents reclamation (the docs page is silent); the 10 TB/month Always Free outbound allowance.
- That Caddy leaves response headers (`ETag`, `Vary`, `Access-Control-*`) untouched (Caddy's docs page I read does not say; section 9 tests it); that it asks for the certificate at startup; that its redirect is a 308.
- Caddy's admin API: by default Caddy also opens a management API on `localhost:2019` (from memory, I did not fetch the page). It is only reachable from the VM itself and I left it as it is; anyone with a login on the VM could use it,
  which today is only you.
- Java 8 before about 8u141 lacking ISRG Root X1; the address `letsencrypt.org/certs/isrgrootx1.pem`; the OpenComputers error wording; GTNH's Java 17+ setup.
- Memory numbers (about 70-120 MB per worker) and the Oracle console menu names.
- `iptables` insert, `netfilter-persistent save`, the swap file, the systemd unit and Caddyfile were reviewed but **never run on a real VM**. `caddy validate` also runs inside `setup.sh` on the VM.

## 16. If something goes wrong

| Symptom | Likely cause and fix |
| --- | --- |
| `setup.sh` says the secrets file does not exist or a line is missing | Do step 7d, then run it again |
| `setup.sh` says DATABASE_URL looks like the direct connection | Replace it with the session pooler string (step 7c) |
| `apt` says `Could not get lock /var/lib/dpkg/lock-frontend` | Ubuntu is installing its own updates (common in the first minutes after the VM is created). `setup.sh` waits up to 5 minutes by itself; if it still fails, wait a few minutes and run it again |
| `setup.sh` says it could not connect to the database | Wrong password or typo; pooler vs direct (see the three causes it prints). Edit with `sudo nano /etc/gtnh/gtnh.env` and run it again |
| `curl` to `https://HOST` times out | A port is closed. Check the Oracle security list (step 5), then `sudo iptables -S INPUT` must list `--dport 80` and `--dport 443` |
| Certificate error or `curl` fails with SSL errors | Caddy may still be getting the certificate: wait a minute and read `sudo journalctl -u caddy -n 50 --no-pager`. Most common cause: DuckDNS does not point at the VM yet. Fix DuckDNS, then `sudo systemctl restart caddy` |
| `502 Bad Gateway` | gunicorn is down: `sudo journalctl -u gtnh -n 50 --no-pager`, then `sudo systemctl restart gtnh` |
| Game gets `401` | `UPDATE_API_KEY` on the server differs from the game's key file |
| Game cannot connect or reports an SSL/handshake error | Check `https://HOST/summary` from your PC works first. If it does, follow section 10 (Java and certificate trust); if the in-game test in 10c works but the script does not, tell Claude the exact message |
| `HEALTH CHECK FAILED (last status: 503)`, or `/summary` says `Database schema is out of date.` | The SQL file named in the `DATABASE SCHEMA IS OUT OF DATE` log line has not been run. Run it (`docs/db-changes.md`), then deploy again |
| `gtnh-deploy` ends with `HEALTH CHECK FAILED` | It already rolled back by itself if it could. Read `sudo journalctl -u gtnh -n 80 --no-pager`, fix the problem in the code, push, and deploy again |
| Instance creation says "Out of host capacity" | Try again later, or another time of day. Do not switch region (home region is permanent); if it keeps failing for A1, use the E2 Micro |
| Dashboard still shows old data | Vercel was not redeployed after setting `VITE_API_BASE`, or the game still points at the old URL |

## 17. Optional: a desktop and remote desktop (RDP)

Use this if you want to manage the VM through a graphical desktop (terminal, browser, file manager) instead of only SSH. The API does not need it. Do sections 4 to 11 first, over SSH
(there is no desktop yet); add the desktop afterwards, when the API already works. Once it exists, **every command in this guide marked "on the server" or "on the VM" can be typed in the
desktop's terminal** (Applications menu, Terminal Emulator) instead of in an SSH window; it is the same machine and the same shell.

### 17a. Memory: choose the shape for it

- **E2.1.Micro (1 GB):** the API (two gunicorn workers about 250 MB, Caddy, Ubuntu itself) already uses most of the memory (estimates, section 15; not measured). A desktop session plus xrdp needs several hundred MB more (my estimate, not measured),
  so it would live in swap: slow and unreliable. Only as a fallback: `setup.sh --desktop` then makes a 2 GB swap file instead of 1 GB and prints a warning.
- **A1.Flex (Arm):** recommended for a desktop. Oracle's Always Free page (fetched 2026-12-17) says the Always Free total is **2 OCPUs and 12 GB** (1,500 OCPU hours and 9,000 GB hours a month), and does not mention 4 OCPU / 24 GB (older figures
  that circulate elsewhere); follow what the console shows as free-eligible, but do not plan on more than the page says. For example one instance with 2 OCPU / 12 GB. A1 capacity in your region is unverified and varies over time; the only A1 exclusion in Oracle's docs names Chuncheon.
- The API settings follow the RAM (section 15): on 12 GB `setup.sh` picks 4 workers and a 3000 MB cap. Re-run `setup.sh` after changing anything about the machine.

### 17b. Install it

Over SSH, after the API works:

```bash
sudo bash ~/setup.sh gtnh-yourname.duckdns.org <ORACLE-PUBLIC-IP> --desktop
```

It is safe to re-run: it does not move the code and does not repeat the 585-check test run (that runs until it has passed once). I used a flag in the script instead of loose steps because it is repeatable, and because the safety check below is automatic:

- Installs `xfce4 xfce4-terminal dbus-x11 x11-xserver-utils xrdp xorgxrdp` with `--no-install-recommends`. XFCE is a light desktop; skipping the "recommended" extras keeps out a login screen manager, office apps and other memory users.
- Switches off any local login screen (`lightdm`, `gdm3`, `sddm`): this machine has no monitor.
- Adds `xrdp` to the `ssl-cert` group (so it can read its certificate key) and writes `xfce4-session` into `~/.xsession` of the user `ubuntu`, so an RDP login starts XFCE.
- Sets `port=127.0.0.1:3389` in `/etc/xrdp/xrdp.ini` (if xrdp does not accept that form, the script tries `tcp://127.0.0.1:3389`, which I recall from xrdp's own example comments; the xrdp man page I read documents `address:port` and says to check the .ini for examples. Either way the `ss` check below decides, so a form xrdp misreads cannot leave it open) (the original is kept as `xrdp.ini.orig`) so xrdp **listens on this machine only**. The xrdp manual page says that giving an address with the port limits which interface it listens on; I read that page, but the real test is below.
- Restarts xrdp and then checks with `ss` what listens on port 3389. **If it is anything other than `127.0.0.1:3389`, the script stops and disables xrdp and exits with an error** (it fails closed).
- Does **not** open port 3389 in the VM firewall, and you must not open it in the Oracle security list either (see 17d).

By hand, the equivalent is: `sudo apt install --no-install-recommends xfce4 xfce4-terminal dbus-x11 x11-xserver-utils xrdp xorgxrdp`, then `echo xfce4-session > ~/.xsession`, then edit `port=` in `/etc/xrdp/xrdp.ini` and `sudo systemctl restart xrdp`.
**I have not run any of this on a real VM** (package names, the xrdp setting and the session file follow common recipes and the manual page).

Check it yourself (on the server):

```bash
sudo ss -ltnp | grep 3389      # must show 127.0.0.1:3389 and nothing like 0.0.0.0:3389 or *:3389
```

### 17c. Give the ubuntu user a password (for the RDP login)

Oracle's Ubuntu images use key-only SSH, so `ubuntu` has no password, and the RDP login screen needs one. On the server:

```bash
sudo passwd ubuntu
```

Type it twice (nothing is shown while you type, and it is not saved in the shell history). Make it strong: 16 or more characters, for example four or more unrelated words, unique to this machine, kept in your password manager.
Then check that SSH still refuses passwords (only keys work): `sudo sshd -T | grep -iE '^(passwordauthentication|kbdinteractiveauthentication)'` must print **two** lines, `passwordauthentication no` and `kbdinteractiveauthentication no`. If either says `yes`, someone could try to guess the new password over SSH: stop here and tell Claude before continuing (do not leave it like that), and until it is fixed do not expose anything else.

### 17d. Connect safely: through an SSH tunnel (do not open port 3389)

**Never add a rule for port 3389 open to `0.0.0.0/0` (the whole internet).** Remote desktop ports are scanned and attacked constantly. The VM's own firewall also still blocks 3389, and xrdp listens only on localhost, so both layers keep it closed.
Instead the remote desktop travels *inside* your SSH connection. On your PC, in PowerShell, start the tunnel and leave that window open (it prints nothing; that is normal):

```powershell
ssh -i $env:USERPROFILE\.ssh\oracle_gtnh -N -L 3390:localhost:3389 ubuntu@<ORACLE-PUBLIC-IP>
```

This forwards port 3390 on your PC to port 3389 on the VM, through SSH. (3390 rather than 3389, because your PC may already use 3389 itself if Remote Desktop is turned on there. If it does not, 3389 works too.)

Then press **Win + R**, type `mstsc`, Enter. In **Computer** type `localhost:3390` and click **Connect**. (Remote Desktop Connection is part of Windows 10, also the Home edition, from memory.) A certificate warning for `localhost` is expected (xrdp uses a self-signed one; the SSH tunnel already encrypts the link): continue.
On the xrdp login screen leave **Session** as `Xorg`, **username** `ubuntu`, and the password from 17c. When you are done, log out of the desktop (Applications menu -> Log Out) and close the tunnel window with Ctrl+C.

Check from your PC that port 3389 is closed to the internet (with the tunnel running or not, this tests the VM's public address): `Test-NetConnection <ORACLE-PUBLIC-IP> -Port 3389` should say `TcpTestSucceeded : False`.

**Fallback, less safe: allow 3389 only from your own address.** Only if the tunnel is impossible. Home IP addresses change, so this breaks (or lets someone else in) when your provider gives you a new one, and the RDP service is exposed to the internet for that one address.
1. Find your current public IP (any "what is my IP" site).
2. Oracle security list (step 5): add an ingress rule, Source CIDR `<YOUR-IP>/32`, TCP, destination port `3389`.
3. On the server: `sudo iptables -I INPUT 1 -p tcp -s <YOUR-IP> --dport 3389 -m conntrack --ctstate NEW -j ACCEPT` and `sudo netfilter-persistent save`.
4. Make xrdp listen on all interfaces: `sudo sed -i 's|^port=127.0.0.1:3389|port=3389|' /etc/xrdp/xrdp.ini` and `sudo systemctl restart xrdp`. Then connect `mstsc` to `<ORACLE-PUBLIC-IP>`.
5. Remove the rule and revert when you are done (re-running `setup.sh ... --desktop` sets xrdp back to localhost only).

### 17e. Living with it

- A closed RDP window leaves your desktop session running and holding memory. Log out when you are done, especially on a small machine.
- xrdp starts by itself after a reboot; the desktop session does not (it starts when you connect).
- If a small box about "Authentication required to create a color managed device" appears after login, it is a known nuisance with xrdp sessions (from memory, unverified): cancel it.
- Security updates for xrdp and XFCE come from Ubuntu's normal package updates; the monthly `sudo apt update && sudo apt upgrade -y -o Dpkg::Options::=--force-confold` in section 13 covers them. Whether unattended-upgrades alone covers every package from Ubuntu's `universe` section is unverified.
- Idle reclamation with a desktop: see the paragraph in section 14.

## 18. Installing on a machine that also runs other things

For a machine that already exists and is used by others, for example the friend's Ubuntu machine that also hosts the GTNH Minecraft server. Facts from the owner's terminal on 2026-12-19: Ubuntu 24.04.5, Python 3.12.3, 2 vCPU, QEMU virtual machine,
11 GiB RAM (1.6 GiB used while the Minecraft server was not running), no swap; `iptables` INPUT with policy ACCEPT, a jump to Tailscale's `ts-input`, accept for established connections, icmp, loopback, TCP 22, TCP/UDP 25565 and a final
`REJECT --reject-with icmp-host-prohibited`; xrdp listening on `*:3389` (reached over Tailscale, since iptables rejects 3389 from the internet); a GTNH server on 25565 (a separate app that the friend starts by hand inside his remote-desktop session, not a system service). The hosting provider is not confirmed (the ruleset looks like Oracle's Ubuntu image).

### 18a. What replaces sections 2 to 5

There is no Oracle account, VM or SSH key to create. You still need:
1. **A terminal with `sudo` on that machine** (the friend's desktop session or SSH). Everything marked "on the server" in this guide is typed there.
2. **The machine's public IPv4 address**, for DuckDNS (section 6). It is in the provider's console; on the machine, `curl -s https://ifconfig.me` also prints it (this asks that outside site, which sees the address anyway).
3. **Ports 80 and 443 reachable from the internet** (or only 443 with `--no-port-80`, see 18b). The script opens them in the machine's own firewall. **If this is a cloud VM (for example Oracle), the provider's network firewall must also allow TCP 80 and 443** (for Oracle: the VCN security list, section 5); the friend may have to do that. If the machine is at someone's home, the router must forward 80 and 443 to it.
4. Section 1's rule applies: push `main` including `deploy/oracle/` first. Then get the scripts onto the machine, for example `git clone https://github.com/sozonokishi/GTNH-Status-Checker.git ~/gtnh-src` and run `~/gtnh-src/deploy/oracle/setup.sh`.

Then follow sections 6 and 7 (hostname, secrets file) as written, run setup as below, and continue with sections 9 to 12.
**Be aware who can read the secrets:** `/etc/gtnh/gtnh.env` is readable by root, and anyone with `sudo` on this machine is root. `DATABASE_URL` is full access to your database and `UPDATE_API_KEY` lets anyone write data. Only do this on a machine whose administrators you trust,
and when you move away from it later, change the database password and the key.

### 18b. Run the setup

```bash
sudo bash setup.sh gtnh-yourname.duckdns.org <PUBLIC-IP> --shared-host
```

(`--shared-host` cannot be combined with `--desktop`; the script refuses.) Re-running is safe and never moves the code, as before. Optional flags:
- `--create-swap`: make a 1 GB swap file (see 18c.4).
- `--no-port-80`: open **only port 443** in the machine's firewall (default is 80 and 443). Caddy then has to prove the hostname to Let's Encrypt on port 443 (the "TLS-ALPN" challenge). **I have not verified that this works without extra Caddy settings, or that this machine can get a certificate this way: it is unverified until the certificate has actually been issued.**
  **Switching to `--no-port-80` also closes port 80 if it was open before**: the script removes the rule it had added (and only that rule). The choice is stored in `/var/lib/gtnh-deploy/ports`, so re-runs and the boot-time firewall service keep it. Caddy itself still listens on port 80 on the machine (the script checks that port is free); only the firewall hole is not opened.
  If the certificate cannot be issued (`sudo journalctl -u caddy -n 50 --no-pager` mentions a failed challenge), open 80 **temporarily**: `sudo /usr/local/sbin/gtnh-open-web-ports 80 443`, then `sudo systemctl restart caddy`, wait for the certificate, and later close it again with
  `sudo iptables -D INPUT -p tcp --dport 80 -m conntrack --ctstate NEW -j ACCEPT` (this temporary rule is not remembered after a reboot or a re-run; to make 80 permanent, run setup again with `--open-port-80`).
- `--open-port-80`: go back to 80 and 443.

### 18c. What `--shared-host` does differently, and why

1. **xrdp and desktop packages are never touched.** Binding xrdp to localhost (what `--desktop` does) would break the Tailscale remote desktop the friend already uses, so the two options exclude each other.
2. **The friend's apt and update setup is left as it is; only automatic reboots are switched off.**
   - Not changed: `/etc/apt/apt.conf.d/20auto-upgrades` (so whether automatic security updates run stays whatever the friend has) and `Remove-Unused-Dependencies`. The script only installs the `unattended-upgrades` package if it is missing, and prints the current state at the end (read only).
   - Added: one file of its own, `/etc/apt/apt.conf.d/52gtnh-no-reboot`, containing `Unattended-Upgrade::Automatic-Reboot "false"`, so this machine never reboots by itself. A reboot would end the remote-desktop session in which the friend's Minecraft app runs. Reboot only by agreement with the friend.
   - **Possible side effect I could not check (unverified): Ubuntu's `needrestart` can restart services after an update, and `xrdp` might be among them. Restarting xrdp could end the RDP session the Minecraft server runs in.** The kit does not change anything about this; ask the friend before changing it. Read-only checks (change nothing):
     ```bash
     grep -E '^\s*\$nrconf\{restart\}' /etc/needrestart/needrestart.conf /etc/needrestart/conf.d/* 2>/dev/null
     grep -n xrdp /etc/needrestart/needrestart.conf /etc/needrestart/conf.d/* 2>/dev/null
     ```
     From memory, `'a'` means services are restarted automatically, `'l'` means they are only listed, `'i'` means it asks; and an `override_rc` entry for xrdp (set to 0) would mean "do not restart it". If the first command prints nothing or `'a'` and the second prints nothing, xrdp may get restarted after an update.
3. **Conservative API settings whatever the RAM:** 2 workers x 4 threads and a 700 MB memory cap. The Minecraft server will take most of the 11 GiB when it runs, and the API is small (about one request a minute from the game plus the dashboard).
   The service also gets a lower priority than the other services: `Nice=5`, `CPUWeight=50` (default is 100), `IOWeight=50`, and `OOMScoreAdjust=500`. Why: the Minecraft server's game loop is sensitive to delays, so when the CPU is busy the API should wait;
   and if memory ever runs out, the kernel is then more likely to stop the API than the Minecraft server. These weights only matter when the machine is busy. I did not measure their effect. The 585-check test run during setup is also started at low priority (`nice 15`);
   it still uses CPU for several minutes, so do it when the Minecraft server is stopped or quiet.
4. **No swap by default.** On a shared machine creating swap changes behaviour for everyone, so the script only prints a note. Existing swap is left alone. `--create-swap` makes a 1 GB swap file. With no swap, a memory spike can end in an out-of-memory kill; whether to add swap is the friend's call.
5. **The web ports are opened by a small boot-time service, not by `netfilter-persistent`.** What I checked and what I could not:
   - Tailscale (the iptables mode) creates its own chains (`ts-input` and others) and inserts a jump to them at the start of `INPUT` when it starts ([Tailscale netfilter modes](https://tailscale.com/kb/1593/netfilter-modes)).
   - `netfilter-persistent save` stores the *whole current ruleset*, which would include those chains and the jump. At boot the saved file would be restored first and then Tailscale adds its rules again, so a duplicate jump is plausible (my inference, not documented; I did not test it).
   - Restoring the saved file replaces the entire ruleset at once ([a Launchpad bug report](https://answers.launchpad.net/bugs/1949643) describes `iptables-restore` without `--noflush`), which is a bigger change than this project should make on someone else's machine.
   - So `setup.sh --shared-host` installs neither `iptables-persistent` nor `netfilter-persistent` (if the latter is already there, it says so and leaves it alone). It writes `/usr/local/sbin/gtnh-open-web-ports` and a service `gtnh-firewall` that runs it at boot (after the network, `netfilter-persistent` and `tailscaled`, and before Caddy). The ports come from `/var/lib/gtnh-deploy/ports`.
   - How the helper works: it reads `iptables -w -S INPUT` (the "save" format, which does not depend on the iptables version; an earlier idea of parsing `iptables -L` was dropped because newer iptables may print protocol numbers there), finds the **first unconditional catch-all `-A INPUT -j REJECT ...` or `-A INPUT -j DROP` rule**, and inserts `-p tcp --dport <port> -m conntrack --ctstate NEW -j ACCEPT` just in front of it.
     Rules limited to one source address or interface do not count as "already open".
   - If **our own** rule (exactly the text above) exists but sits after the catch-all, where it never acts, it is deleted **by its exact rule text, never by number**, and inserted again in front. A rule that belongs to the friend is never deleted, only ours.
   - If there is no unconditional catch-all and the chain's last rule is a REJECT or DROP that is limited (by `-i`, `-p`, a source, ...), the helper **does not append after it**: it exits with an error that shows the rule and tells you to add the ACCEPT in front of it by hand. With no REJECT/DROP at all it appends. It does the same for `ip6tables` when that has an INPUT chain.
   - After inserting, **it checks that every wanted rule exists and sits before the catch-all, and exits with an error if not**; that shows up as a failed `gtnh-firewall` service and makes `setup.sh` stop with a message. Nothing else in the ruleset is touched.
   - When the stored port list is `443` (`--no-port-80`), the helper also **removes our own port-80 rule** (and only that exact, unrestricted rule; a source-limited rule of the friend for port 80 stays), for iptables and ip6tables. On a dedicated machine, `setup.sh` does the same and then runs `netfilter-persistent save`.
   - I tested the helper against fake `iptables` programs that keep the INPUT chain in `-S` format (old `-m state` style rule for port 22 and a Tailscale jump, as on the owner's machine; one fixture ends in `-A INPUT -j DROP` with our 443 rule misplaced after it): rules went in just before the REJECT or DROP, a second run changed nothing,
     misplaced rules were deleted by text and re-inserted in front, a friend's source-limited port-80 rule was left alone, `443`-only removed only our port-80 rule, a chain ending in `-i eth0 -j REJECT` made it fail with the message, and a fake whose insert puts rules at the end made it fail loudly. It has **not** been run against real iptables or Tailscale.
   - Weak point: if some other tool loads the base rules *after* this service at boot, it would wipe the rules. After the first reboot check: `sudo iptables -S INPUT | grep -E 'dport (80|443)'`. If nothing shows, run `sudo systemctl restart gtnh-firewall` and tell Claude.
   - To remove it: `sudo systemctl disable --now gtnh-firewall`, delete `/etc/systemd/system/gtnh-firewall.service` and `/usr/local/sbin/gtnh-open-web-ports`, and delete the rules with `sudo iptables -D INPUT -p tcp --dport 80 -m conntrack --ctstate NEW -j ACCEPT` (and the same for 443).
6. **Provider firewall:** see 18a, point 3. The script reminds you at the end.
7. **Ports must be free, checked before anything is opened:** the script first checks that nothing but Caddy listens on 80 or 443, and stops with the program names if something does (the owner's `ss` output showed nothing there), **before** it changes the firewall or installs Caddy. It also checks that 127.0.0.1:8000 is free or already held by this service. Caddy and the Minecraft server (25565) do not conflict.
8. **Names that could collide with the friend's setup:** the service user is `gtnh-api` (not `gtnh`, which might be the user running the Minecraft server), and `/opt/gtnh`, `/opt/gtnh-venv`, `/etc/gtnh`, `/var/lib/gtnh-deploy`, `gtnh.service`, `gtnh-firewall.service` are used.
   The script stops if the user already exists and `/opt/gtnh` is not ours, or if `/opt/gtnh` has something else in it. If the friend's Minecraft files are under one of those paths, tell Claude before running. `sudo gtnh-deploy` finds the right user by itself.
9. The system-wide journal size setting (`SystemMaxUse`) is not changed.

### 18d. The in-game test (section 10) on the same machine

The game and the API now share a machine, but still run the test from section 10 and **use the public hostname, not `localhost` or the machine's private address**: OpenComputers blocks local and private addresses by default (as reported to me; I did not check OpenComputers' config).
Section 10c is otherwise the same: `for c in require("internet").request("https://HOST/summary") do io.write(c) end` must print `{"counts":...`. Because the server is probably Java 17 or newer (lwjgl3ify), it should trust Let's Encrypt's root, which I believe is true of current Java 17 builds, but the test is required anyway.
If the in-game request times out while the same URL works from your own PC, the machine may not be able to reach its own public address from inside (a "hairpin" limit of some networks); tell Claude. Check the Java that the Minecraft server really uses with section 10a.

Everything else (deploys, rollback, logs, cut-over, undo) works as written. The cut-over and its gating test stay exactly as in sections 10 and 11.
