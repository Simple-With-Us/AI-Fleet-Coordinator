# The One Wake Router:  Install And Canary

Refs AFC-694 and OPS-1048.  This is the runbook for putting the one wake router on the server as the `jay` user and proving one wake end to end, for any seat.  Nothing here is armed by merging it:  the installer and the canary are two scripts someone runs by hand, and every Infisical write and every arming step below is the owner's.

The router serves every seat from one process (`afc-wake-router.service`, merged in #1816):  the Eavesdropper posts each seat's wake to `/wake/<SEAT>`, the router picks the chat, and the seat's platform module delivers it.  The scripts live beside the unit templates in `scripts/simple_tools/server/`:

| File | What it is |
|---|---|
| `install-wake-router.sh` | Fetches origin/main through the installed seat's managed `simple-git`, then installs a local archive of that commit and writes both user units.  It refuses to run as root, never uses `sudo`, never writes an Infisical value and never starts anything unless `--start` is passed.  `--dry-run` fetches the source and lists refusals without changing the installation.  `--uninstall` removes exactly what it installed.  It never removes a release it did not create or that a unit names, and it refuses to replace a running router process that is not its own release entry point. |
| `wake-router-canary.sh` | Reads `/health/<SEAT>`, sends exactly one `simple-tools-wake/1` body to `/wake/<SEAT>` addressed to one letter, and follows its receipt.  `--test` asks for the pick and delivers nothing;  `--follow` sends nothing and follows a wake the Eavesdropper already sent. |
| `afc-wake-router.service` | The router's user unit template (#1816):  loopback `127.0.0.1:8794` only. |
| `afc-wake-tls.service` | The TLS front's user unit template:  `socat` as `jay` on the tailnet address, port 8795, passing each connection to the router on loopback.  It serves the certificate and key the root timer `afc-wake-tls-renew` keeps in `/etc/afc-wake-router/tls` (below).  It was modelled on the `zc-wake-tls.service` unit of the retired ZC bridge (stopped Nov 29, 2026). |

## What The Installer Puts Where

Everything is owned by `jay`, under `jay`'s home:

- `~/.local/share/afc-wake-router/releases/<sha>/scripts/`:  origin/main's `scripts/` from `git archive`, with `~/.local/share/afc-wake-router/current` pointing at it.  The router's unit runs `releases/<sha>/scripts/simple-chat wake-router serve`, so a checkout's working tree is never imported or run, and the running process's command line names the release it uses.  At the end of each install, a release is removed only when it is neither the newest nor the one the router's running process (its `MainPID`) runs from, so installing A, then B, then C without a restart keeps A while the router still runs it.  If the installer cannot read which release that process runs, it keeps every release.  Two more releases are always kept:  one this installer did not create, because another seat put it there, and one that one of its own units or their drop-ins names, because that drop-in may still point at it and the next restart would then find nothing to run.  A release already installed is never rebuilt.
- `~/.config/systemd/user/afc-wake-router.service` and `afc-wake-tls.service`:  rendered from the archive's templates, each with an `# Installed by install-wake-router.sh` first line.  A unit already there without that line is never overwritten.
- `~/.config/afc-wake-router/env`, mode 0600:  only `FLEET_KNOBS_INFISICAL_TOKEN`, the service token `afc-wake-router-ro` (read-only, scoped `prod:/wake-router` in AI Fleet Coordinator), plus comments.  The installer moves it there from `~/.config/infisical-staging/afc-wake-router.env`.  It refuses an `export ` prefix, quotes, a second name or a file anyone but `jay` can read.  There is no key file:  the router reads `WAKE_ROUTER_KEY` from `/wake-router` through `fleet_knobs` and holds it in memory.
- Nothing for TLS:  the front reads `/etc/afc-wake-router/tls/cert.pem` and `key.pem`, which the root timer `afc-wake-tls-renew` keeps (see The Tailnet Certificate And Its Renewal).  The installer refuses until that folder is a real folder owned by root, group `jay`'s primary group, mode 0750, holding a certificate 0644 and a key 0640, both of them regular files `jay` can read.  Installs before AFC-1111 copied the pair to `~/.local/state/afc-wake-router/tls/`;  `--uninstall` still removes that copy, and `--tls-cert` and `--tls-key` are now refused.

Before it writes anything, it checks:  that lingering is on for `jay`;  that no root unit named `*wake-router*` is left in `/etc/systemd/system` (it prints the owner's removal command and never runs it);  that the router binds a loopback address on the allowlist and that every port is plain decimal, above 1024 and never 8791 or 8793 (8793 is `zc-wake-tls.service`);  that the tailnet address is in Tailscale's CGNAT range (the /10 starting at 100.64);  that `socat` is installed;  that `/usr/bin/python3`, which the router's unit runs, is Python 3.11 or newer;  and that `/wake-router` holds `WAKE_ROUTER_DELIVERY_ENABLED`, `WAKE_ROUTER_KEY` and `WAKE_ROUTER_MAC_SSH`, with `WAKE_ROUTER_MAC_SSH` equal to `mac-wake`.  It reads those by name through `fleet_knobs`, running the archive's code under `/usr/bin/python3` with the staged token, and prints presence only, never a value.  `WAKE_ROUTER_DELIVERY_SEATS`, `SIMPLE_TOOLS_OPERATOR_REGISTRY_URL` and `SIMPLE_TOOLS_OPERATOR_REGISTRY_KEY` are reported and not required:  without the registry values the router answers `registry-not-configured` in `/health/<SEAT>`.

Every `systemctl --user` call carries `XDG_RUNTIME_DIR` (the caller's, else `/run/user/<uid>`), so it reaches the user manager.  `--start` is refused while delivery is armed, or while the installer cannot confirm it is off.  It starts a stopped unit and restarts one running stale code (a new release, a changed unit or a pending daemon reload).  Before it does, it reads the running process.  A process that is not this installer's own release entry point, another seat's qualification launcher or a release this installer did not create for instance, is named and refused, because a restart would replace that program and the armed work it holds;  `--replace-running-program` is the only way to go ahead, and the controlled upgrade checks the same custody itself.

## Controlled Upgrade And Recovery

`bash scripts/simple_tools/server/install-wake-router.sh --controlled-upgrade --start` replaces the running router.  It runs the new release through a canary that delivers nothing, stops the front and then the router, checks the wake custody on disk, installs the release, starts it quiesced and activates it only when its health matches the canary's.  A failed upgrade exits nonzero and says what became of the old service (AFC-1107):

| Where it failed | What happens |
|---|---|
| Before any stop | Nothing is changed, and both units keep running. |
| After a stop, but before the stopped custody was verified | Nothing is started.  A person recovers. |
| After the verified stop, before activation was requested, with custody unchanged | The installer puts the old units and the `current` link back, starts the old router and then the front, and reports `old service: running again and healthy`. |
| After the verified stop, before activation, but custody changed or a unit would not stop | Nothing is started.  A person recovers. |
| After activation was requested | Never rolled back.  A person decides from the preserved custody. |

A restore that cannot finish says why, after `old service: not started again` or, once the old router was started, `old service: started, but not verified healthy`, which also says whether the TLS front was started.  An old router that started but does not answer healthy within two minutes is left running.  While it answers unhealthy it is reloaded every 15 seconds, so it reads its settings again even when the new release's failed read left the marker that skips a read.  The front starts only behind a router proven to be the old release:  as soon as that router answers with no seat missing its routine key, and otherwise when the wait ends, however it ends (two minutes, Ctrl-C or an error).  It is not left stopped, because nothing but a person would start it again.

The failure is reported before the restore begins.  From the moment a failure after a stop is being handled, the installer ignores SIGHUP and SIGTERM until it has said the outcome, so a dropped ssh session does not cut the restore short.  An installer that is killed before that, or with SIGKILL, restores nothing.

To recover by hand, first read `stopped-census.json` and `recovery-census.json`, where they exist, in the newest `~/.local/share/afc-wake-router/upgrade-custody-*/`, and settle any delivery they leave in doubt.  Then point `current` back at the `release` named in that folder's `custody.json`, copy its two unit files into `~/.config/systemd/user/`, run `systemctl --user daemon-reload`, and start the router and then the front.

The router itself tries a failed startup read of `/wake-router` again before it serves without its routine key:  it waits 1, 3 and 6 seconds before further reads and starts none that would pass 14 seconds.  A grant refused when the token is verified, or an expired token, is not retried at startup.  While no read has worked, it then reads again every 30 seconds instead of at its refresh interval.  The installer's own check of the staged token ignores the marker a failing router leaves, so a replacement token can be installed while the old one is still failing.  A failed read's reason carries the HTTP status where there is one, such as `scoped-read-failed-http-429`;  `-http-0` means no usable HTTP answer came back.

## The Tailnet Certificate And Its Renewal

The front serves the server's tailnet certificate (the current one expires **Jan 21, 2027 at 9:05pm**).  It caps itself at 32 connections at once and refuses TLS older than 1.2.  `tailscale cert` refuses the `jay` account ("Access denied: cert access denied", December 24, 2026), and `tailscale set --operator=jay` would give `jay` the whole tailnet client, so one narrow **root** timer renews it (AFC-1111).  This is the one deliberate exception to "everything runs as `jay`":

- `scripts/systemd/afc-wake-tls-renew.timer` runs `afc-wake-tls-renew.service` daily.  The service runs `/usr/bin/python3 -I /usr/local/libexec/afc-wake-tls-renew.py`, a root-owned copy of `scripts/simple_tools/server/wake_tls_renew.py`, never a file under a folder `jay` can write.  It may write only `/etc/afc-wake-router/tls` and its own state folder `/var/lib/afc-wake-tls-renew` (`ProtectSystem=strict`, `ProtectHome=read-only`, `NoNewPrivileges`, `PrivateTmp`).
- The certificate's DNS name is in `/etc/afc-wake-router/cert-name` (root, 0600), one line, and nowhere in the repo.
- Each run calls `/usr/bin/tailscale cert` into the root-only staging folder, checks the pair (it parses, names the host, is valid now, and the key is the certificate's), and compares it with the installed pair.  Only a difference is written:  each file goes to a new name in the folder and is renamed over the old one, owner root, group `jay`'s primary group, certificate 0644, key 0640, folder 0750.  Every folder on the way is checked to be a real folder owned by root that nobody else can write, and files are opened with `O_NOFOLLOW`, so no link `jay` makes can steer a root write.
- **How the front picks up a new certificate.**  socat loads the certificate once, when it starts:  measured December 25, 2026 with socat 1.8.1.1, a swapped file was not served by the running process and was served after a restart.  So only on a run where the pair changed, the job runs `systemctl --user --machine=jay@.host try-restart afc-wake-tls.service` (a stopped front stays stopped) and then connects to the front and checks that it serves the new certificate's SHA-256 fingerprint.  A restart that fails, or a front that still serves the old certificate, fails the run and leaves `/var/lib/afc-wake-tls-renew/restart-pending`, so the next run restarts again even though the pair is unchanged.
- A run fails (exit 1, visible in `systemctl --failed`) when anything above fails or when the installed certificate has less than 14 days left.  It never prints the key, the host name or the tailnet address.  The credential renewal job keeps watching the certificate's end date (`certificate:wake-router-tls`).

### Installing The Renewal (A Person With Root)

`SHA` is the reviewed main commit that holds this section.  Steps 1, 2, 3, 5 and 6 need root;  step 4 is the router's own install as `jay`.

1. The root folders and the name file:
   ```sh
   sudo install -d -o root -g root -m 0755 /etc/afc-wake-router
   sudo install -d -o root -g "$(id -g jay)" -m 0750 /etc/afc-wake-router/tls
   sudo install -o root -g root -m 0600 /dev/null /etc/afc-wake-router/cert-name
   sudoedit /etc/afc-wake-router/cert-name
   ```
   Write one line, the front's tailnet DNS name:  the name the front serves today, shown by `openssl x509 -noout -ext subjectAltName -in ~/.local/state/afc-wake-router/tls/cert.pem`.
2. The job and its units, from the reviewed commit (run as `jay` in the AI-Fleet-Coordinator checkout after `git fetch`):
   ```sh
   git show SHA:scripts/simple_tools/server/wake_tls_renew.py | sudo install -o root -g root -m 0755 /dev/stdin /usr/local/libexec/afc-wake-tls-renew.py
   git show SHA:scripts/systemd/afc-wake-tls-renew.service | sudo install -o root -g root -m 0644 /dev/stdin /etc/systemd/system/afc-wake-tls-renew.service
   git show SHA:scripts/systemd/afc-wake-tls-renew.timer | sudo install -o root -g root -m 0644 /dev/stdin /etc/systemd/system/afc-wake-tls-renew.timer
   git show SHA:scripts/simple_tools/server/wake_tls_renew.py | sha256sum
   sudo sha256sum /usr/local/libexec/afc-wake-tls-renew.py
   sudo systemctl daemon-reload
   ```
   The two sums must be equal.
3. The first run:  `sudo systemctl start afc-wake-tls-renew.service`, then `journalctl -u afc-wake-tls-renew.service -n 20 --no-pager` and `sudo ls -ln /etc/afc-wake-router/tls` beside `id -g jay`.  It must say `installed a new certificate`, and list `key.pem` as `-rw-r-----` and `cert.pem` as `-rw-r--r--`, each with owner `0` and the group id that `id -g jay` prints (compare the number, not a group name).  Its restart line is the first proof that root reaches the front's user manager from inside the unit's sandbox.  The front still reads the home copy at this point, so if the home copy is an older certificate the run ends `does not serve the installed certificate` and keeps the restart owed;  that is expected until step 4.
4. Point the front at the folder:  the next router install (as `jay`, with the same `SHA`;  the controlled upgrade, `--controlled-upgrade --start --expected-sha SHA`, while delivery is armed) rewrites `afc-wake-tls.service` and restarts the front.  The installer refuses until steps 1 to 3 are done.  Then compare `openssl s_client -connect "$(tailscale ip -4):8795" -servername "$(sudo cat /etc/afc-wake-router/cert-name)" </dev/null 2>/dev/null | openssl x509 -noout -fingerprint -sha256` with `openssl x509 -noout -fingerprint -sha256 -in /etc/afc-wake-router/tls/cert.pem`:  they must be equal.
5. Prove the root restart path:  `sudo touch /var/lib/afc-wake-tls-renew/restart-pending && sudo systemctl start afc-wake-tls-renew.service`.  The journal must end `restarted the front;  it serves the new certificate`, and `systemctl --user show -p ActiveEnterTimestamp afc-wake-tls.service` must have moved.  If the restart fails here, the sandbox blocks it:  stop and report, do not loosen the unit by hand.
6. Turn the timer on:  `sudo systemctl enable --now afc-wake-tls-renew.timer`, and check `systemctl list-timers afc-wake-tls-renew.timer`.
7. As `jay`, once step 4 matched:  `rm -r ~/.local/state/afc-wake-router/tls`, the old home copy of the key.

Undo:  `sudo systemctl disable --now afc-wake-tls-renew.timer`, then remove the two unit files and `/usr/local/libexec/afc-wake-tls-renew.py` and run `sudo systemctl daemon-reload`.  Leave `/etc/afc-wake-router/tls` in place while the front reads it.

## Live Steps, In Order

| Step | Who | What |
|---|---|---|
| 1 | The CLAUDE seat (the server seat that owns the router), as `jay` on the server | The certificate renewal must be installed first (The Tailnet Certificate And Its Renewal, steps 1 to 3).  From an AI-Fleet-Coordinator checkout with the assigned-seat CLI configured, run `bash scripts/simple_tools/server/install-wake-router.sh --dry-run --expected-sha SHA` with the full reviewed main commit in place of `SHA`.  It must exit 0.  Then run with the same SHA and `--start` in place of `--dry-run`.  The installer refuses before archiving if main has moved.  If it reports a root unit in `/etc`, lingering off or a missing knob, that step is the owner's before anything else. |
| 2 | The CLAUDE seat, as `jay` on the server | The dry run of the chain, with delivery still off:  `curl -s http://127.0.0.1:8794/health/<SEAT>` must answer `"healthy": true` (the overall `/health` can be 503 while another platform is not installed, so check the seat), then `bash scripts/simple_tools/server/wake-router-canary.sh --seat <SEAT> --letter <XX> --message-id <id> --test`, where the message is a real canary post in the work topic.  It must exit 0, which means the router picked `<XX>`.  The CLAUDE seat points the Eavesdropper's wake for the seat at the front (`https://<tailnet name>:8795/wake/<SEAT>`) and reads the setting back. |
| 3 | The owner, in Muster | Arm delivery:  set `WAKE_ROUTER_DELIVERY_ENABLED` to true and `WAKE_ROUTER_DELIVERY_SEATS` to the seat.  The router reads them at its next refresh, or at once after `systemctl --user reload afc-wake-router.service`. |
| 4 | The owner tags the letter in Zulip;  the CLAUDE seat follows it;  the woken chat confirms | One canary wake.  The owner (or a seat the owner names) posts one message in the work topic that tags `<XX>`.  The Eavesdropper captures it and logs its `wake_id`.  The CLAUDE seat runs `wake-router-canary.sh --seat <SEAT> --letter <XX> --follow <wake_id>`, which must exit 0:  the receipt has the same `wake_id` and `receipt_id`, `picked_letter` is `<XX>` and `delivered` is true.  The woken chat reads the same `wake_id` in its own prompt and says so in the topic.  The CLAUDE seat posts the three together in AFC-694. |

Whether delivery stays armed after step 4 is the owner's call.

Use `--generation G` with `--letter XX` when more than one live generation holds the letter or when verifying a specific chat.  A test sends the generation in the wake and checks the router's pick.  Following a wake checks the generation in its receipt.  Use `--follow WAKE_ID --wait 0` for one immediate receipt read without polling or sending a wake.

## Canary Exit Codes

`wake-router-canary.sh` exits 0 only when it proved the wake:  a test answer that picked `--letter` and says `delivered: false`, or a final receipt with the same `wake_id` and `receipt_id`, the named letter and `delivered: true`.  Either way the pick must name a `session_id` and a `picked_generation`.  The pick must match any supplied `--generation` and `--session` prefix.  A wake must be new:  a POST the router answers with an earlier final record (a reused `--wake-id`) fails and proves nothing.  Exit 0 proves the router's side only:  that the woken chat on that host, at that letter and generation, actually received the wake is read in that chat.  Otherwise it exits 3 when the wake was held (delivery off), 4 when it is dead or `delivered` is false or null, 5 when no final receipt is available within `--wait`, 6 when another target was picked, 1 on an unhealthy seat, a transport or router error, or an answer for another wake, and 2 on bad arguments.  When the named letter is open under another seat's tag, the pick it prints carries `letter_other_seat` with that seat, and the health line it prints first carries `other_seat_rows` once the router has read the platform's history since it started:  the open chats that read left out for that reason.

It runs as `jay` and refuses root.  It reads the bearer `WAKE_ROUTER_KEY` in its own process through `fleet_knobs` from the installed release, with the token in `~/.config/afc-wake-router/env`, and sends it only in the `Authorization` header:  never printed and never on a command line.  It speaks plain http to a loopback IP literal only, uses no proxy and never follows a redirect.  `--poll-seconds` must be a plain decimal from 0.05 to 60.  It needs Python 3.9 or newer for itself, and the router's own floor (3.11) for `fleet_knobs`.

## Undo

As `jay` on the server:

```sh
bash scripts/simple_tools/server/install-wake-router.sh --uninstall --dry-run
bash scripts/simple_tools/server/install-wake-router.sh --uninstall
```

It runs `systemctl --user disable --now` on each unit it wrote, removes those two unit files, reloads the user manager, moves the token back to `~/.config/infisical-staging/afc-wake-router.env` (0600), and removes `~/.local/share/afc-wake-router` and `~/.local/state/afc-wake-router/tls`.  A unit file without its first-line marker is left alone and named.  The router's own state, `~/.local/state/wake-router` (receipts and pending wakes), is kept.  It stops and disables each unit first and checks it is down:  only systemctl's own answers for a stopped unit (`inactive` or `failed`, exit 3 or 4) count.  If a stop fails, or `is-active` answers anything else, nothing, an error or times out, it removes nothing, keeps the token where it is and exits 1.  Disarming delivery is a separate owner step in Muster:  set `WAKE_ROUTER_DELIVERY_ENABLED` to false.

## Tests

`cd scripts && python3 -m unittest simple_tools.tests.test_wake_router_install -v`.  Everything runs under a temporary test root with synthetic paths (`WAKE_ROUTER_TEST_ROOT`, ignored for root):  a synthetic git origin carrying the real unit templates and a stub `fleet_knobs`, stubs for `systemctl`, `loginctl`, `tailscale` and `socat`, and a scripted fake router on a loopback port.  No test touches the real home, `/etc`, `systemctl`, Infisical or the network.
