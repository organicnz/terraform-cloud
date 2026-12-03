# Oracle A1 free-tier capacity watcher

Generic Oracle infrastructure: one Ubuntu 24.04 ARM VM with 2 OCPUs,
12 GB RAM, a 50-GB balanced boot volume, and a public IPv4 address.
There is no application installation or Remnawave configuration.

This stack is deliberately isolated from the parent Oracle stack and its state.
It is restricted to Ashburn, which must be the tenancy home region. The watcher
requires zero existing regional A1 usage, checks root-compartment storage against
the shared 200-GB allowance, and refuses active child compartments requiring a
separate usage review. It does not upgrade accounts. Published free allowances
and account eligibility must still be checked before use; service limits are
not billing allowances.

Requirements: Terraform >=1.5, OCI CLI, Python 3.10+, an existing OCI DEFAULT
profile, and a separate SSH public key. The OCI API key is not an SSH key.

```sh
python3 watch.py \
  --config /absolute/path/to/oci-config \
  --runtime /absolute/path/to/private-runtime \
  --ssh-public-key "$HOME/.ssh/id_ed25519.pub" \
  --ssh-cidr 203.0.113.1/32 \
  --duration 3600 --interval 60
```

Use a private persistent runtime directory outside version control. Do not run
this stack with another backend or lose the runtime state: that state owns the
network and any successfully provisioned instance. The runtime contains state,
saved plans, status.json, checks.jsonl, terraform.log, and a watcher lock. The
script creates new runtime files with owner-only permissions. Credentials are
read from the supplied local config and passed through environment variables;
no private key is copied into the stack. Plans and state may contain account
identifiers and should never be committed.

The watcher first checks usage, initializes and validates Terraform, applies
only the reviewed network creates, then saves one instance launch plan per
availability domain. `--prepare-only` stops after this preparation. Preparation
creates a VCN, internet gateway, route table, security list, and regional subnet.
SSH is restricted to the supplied /32; HTTP and HTTPS are public. No NAT gateway,
load balancer, application, database, or paid image is included.

After preparation, the one-hour timer begins. Every 60 seconds it checks all
three domains in parallel using capacity reports. When AVAILABLE is returned,
it immediately applies that domain's saved Terraform plan. Availability is not
a reservation; a race can still lose capacity. On success it records instance
ID and IP in status.json and exits. On any apply failure it stops for manual
review, because a timed-out call may have created a VM. It never retries another
domain after an uncertain launch, and never accepts update/delete/replacement
plans. Terraform state locking plus a process lock prevent concurrent watchers
using the same runtime. Do not run separate runtimes for the same intended VM.

After the deadline, it exits without launching. An apply already started before
the deadline may finish later. The prepared network remains and is managed by
Terraform. `prevent_destroy` protects a successful instance; review state and
remove that guard explicitly before an intentional destroy. Do not rerun with
instance_enabled=false after a successful launch. For subsequent management,
retain the successful availability_domain and the same backend state and auth.

Keep the host connected and awake. On macOS, prefix the command with
`caffeinate -i`. Status is written locally; no external notifications are sent.
The VM must still be checked for RUNNING state, SSH access, operating-system
health, billing, and application deployment after provisioning.

Validation:

```sh
terraform init -backend=false
terraform validate
terraform fmt -check
python3 -m unittest discover -s . -p 'test_*.py' -v
```
