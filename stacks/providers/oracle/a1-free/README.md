# Oracle free-tier capacity watcher

A generic Oracle stack with no application installation. It watches Ashburn
for the full published Always Free compute allocation, provisioning each VM
as capacity becomes available:

| Resource | Configuration | Boot disk |
| --- | --- | --- |
| Ampere A1 | One ARM VM, 2 OCPUs, 12 GB RAM | 100 GB |
| AMD Micro | Two x86 VMs, 1 GB RAM each | 50 GB each |

Combined boot storage is exactly 200 GB, at balanced performance (10 VPUs/GB).
Ubuntu 24.04 images are selected independently for each architecture. The
watcher never uses paid shapes, the larger paid-tenancy A1 allowance, trial
credits, account upgrades, paid images, NAT gateways, or load balancers.
Published resource eligibility and free allowances should be checked before
running. Service limits alone do not establish free billing eligibility.
Future application traffic and services must also remain within their free
allowances; this watcher does not enforce an account-wide spending cap.

Requirements: Terraform >=1.5, OCI CLI, Python 3.10+, an existing OCI DEFAULT
profile, and a separate SSH public key. The OCI API key is not an SSH key.

```sh
python3 watch.py \
  --config /absolute/path/to/oci-config \
  --runtime /absolute/path/to/private-runtime \
  --ssh-public-key "$HOME/.ssh/id_ed25519.pub" \
  --ssh-cidr 203.0.113.1/32 \
  --duration 86400 --interval 60
```

Keep the host connected and awake; on macOS prefix the command with
`caffeinate -i`. The default duration is 24 hours, beginning after initial
network preparation; pass --duration 0 to remove the deadline. The default
polling interval is 60 seconds. The deadline
includes time spent preparing launch plans. No external notifications are sent.

This stack and its state are isolated from the parent Oracle stack. Ashburn
must be the home region. Preflight refuses active child compartments needing a
separate usage audit, unmanaged A1/Micro instances, regional A1 usage that does
not match managed state, and storage that would exceed 200 GB after completing
the fleet. A prepared network can be reused on a subsequent invocation. A
partial managed fleet is preserved and only missing instances are pursued.

Preparation creates a VCN, internet gateway, route table, security list, and
regional subnet. SSH is restricted to the supplied /32; HTTP and HTTPS are
public. `--prepare-only` stops after preparing the network and launch plans.

Saved launch plans cover every permitted A1 domain and the Micro domain allowed
by the account's service limits. Polls run in parallel, with A1 preferred if both
shapes become available simultaneously. Each apply creates only one VM. After
a success, the watcher reads the updated Terraform state and regenerates plans
for the remaining allocation, preserving existing VMs. It continues until all
three VMs exist or the deadline passes. Capacity reports are not reservations;
a slot can disappear before the apply. Any apply failure stops for manual
review because a timed-out request may have created a VM. It does not blindly
retry another domain or accept update/delete/replacement plans.

State and a process lock prevent concurrent watchers using the same runtime.
Do not use multiple runtimes for the same fleet. Keep the runtime outside
version control: it contains terraform.tfstate, saved plans, status.json,
checks.jsonl, terraform.log, and watch.lock. Newly created runtime files have
owner-only permissions. Auth is read from the provided OCI config and passed
through environment variables; private keys are not copied into the stack.
Never commit credentials, state, or plans.

The network and any successfully created VMs remain after the deadline. An
apply started before expiry may finish later. All VMs have prevent_destroy;
intentional cleanup requires reviewing state and removing that guard. For
subsequent Terraform management, use the same backend/auth, retain the A1
availability_domain and instance_enabled value, and retain micro_count and
micro_availability_domain from successful state. Do not apply default variables
after a successful launch. Verify RUNNING state, SSH, OS health, and actual
billing after provisioning; application deployment is a separate step.

```sh
terraform init -backend=false
terraform validate
terraform fmt -check
python3 -m unittest discover -s . -p 'test_*.py' -v
```

## Persistent macOS service

For unattended operation independent of a terminal or chat session:

```sh
python3 install-service.py \
  --config /absolute/path/to/oci-config \
  --runtime /absolute/path/to/private-runtime \
  --ssh-public-key "$HOME/.ssh/id_ed25519.pub" \
  --ssh-cidr 203.0.113.1/32
```

This installs `~/Library/LaunchAgents/local.oracle-free-capacity.plist`, starts
it immediately, and copies the OCI config (not the API private key) to the
private runtime. It uses no deadline and polls every minute. It starts at user
login and restarts unexpected nonzero exits, throttled to one start per five
minutes. Successful fleet completion and uncertain apply failures exit normally
and are not automatically restarted. A durable `launch-pending.json` marker is
written before each apply; if the process dies during a launch, the next startup
stops for reconciliation. Remove the marker only after checking OCI and Terraform
state for the outcome. Never blindly relaunch an uncertain request.

Logs are bounded: checks.jsonl and terraform.log rotate at 8 MiB with one previous
file retained. Background stdout/stderr are discarded; use status.json for state.
The service keeps the Mac awake while running. It cannot operate while the Mac
is shut down or offline; after reboot it resumes when the user logs in. The host
must have adequate disk space for Terraform state and plans.

Inspect or stop the service:

```sh
launchctl print "gui/$(id -u)/local.oracle-free-capacity"
launchctl bootout "gui/$(id -u)/local.oracle-free-capacity"
```

Before changing an existing service, check that no Terraform apply is in progress.
The installer refuses to overwrite an already loaded service. To remove automatic
startup, unload it and remove its LaunchAgents plist; preserve the runtime state.
