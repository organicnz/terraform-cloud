#!/usr/bin/env python3
"""Prepare Terraform network and launch one A1 instance when capacity is reported."""
import argparse
import concurrent.futures
import configparser
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import shutil
import subprocess
import time
from datetime import datetime, timezone


def validate_plan(document):
    """Accept only creates at the fixed free-tier size, never updates or deletes."""
    allowed = {'oci_core_vcn', 'oci_core_internet_gateway', 'oci_core_route_table', 'oci_core_security_list', 'oci_core_subnet', 'oci_core_instance'}
    for change in document.get('resource_changes', []):
        actions = change['change']['actions']
        if change['mode'] == 'data' or actions == ['no-op']:
            continue
        if change['type'] not in allowed or actions != ['create']:
            raise RuntimeError('Refusing unexpected Terraform change: ' + change['address'] + ' ' + str(actions))
        if change['type'] == 'oci_core_instance':
            after = change['change']['after']
            shape = after['shape_config'][0]
            source = after['source_details'][0]
            if after['shape'] != 'VM.Standard.A1.Flex' or shape['ocpus'] != 2 or shape['memory_in_gbs'] != 12 or int(source['boot_volume_size_in_gbs']) != 50:
                raise RuntimeError('Instance exceeds the fixed free-tier configuration.')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--runtime', required=True, type=Path)
    parser.add_argument('--ssh-public-key', required=True, type=Path)
    parser.add_argument('--ssh-cidr', required=True)
    parser.add_argument('--duration', type=int, default=3600)
    parser.add_argument('--interval', type=int, default=60)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    if args.duration < 1 or args.interval < 30:
        parser.error('Duration must be positive; interval must be at least 30 seconds.')
    network = ipaddress.ip_network(args.ssh_cidr)
    if network.version != 4 or network.prefixlen != 32:
        parser.error('SSH CIDR must identify one IPv4 address (/32).')
    os.umask(0o077)
    args.runtime = args.runtime.resolve()
    args.runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (args.runtime / 'watch.lock').open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    config = configparser.ConfigParser()
    config.read(args.config)
    c = config['DEFAULT']
    if c['region'] != 'us-ashburn-1':
        raise RuntimeError('This stack is restricted to Ashburn.')
    env = os.environ.copy()
    env.update(OCI_CLI_SUPPRESS_FILE_PERMISSIONS_WARNING='True', TF_IN_AUTOMATION='1')
    for variable, key in [('tenancy_ocid', 'tenancy'), ('user_ocid', 'user'), ('fingerprint', 'fingerprint'), ('private_key_path', 'key_file')]:
        env['TF_VAR_' + variable] = c[key]
    env['TF_VAR_ssh_public_key_path'] = str(args.ssh_public_key.resolve())
    env['TF_VAR_ssh_cidr'] = args.ssh_cidr
    stack = Path(__file__).resolve().parent
    tf = [shutil.which('terraform'), '-chdir=' + str(stack)]
    cli = [shutil.which('oci'), '--config-file', str(args.config.resolve()), '--region', 'us-ashburn-1', '--no-retry', '--connection-timeout', '10', '--read-timeout', '20']
    def stamp():
        return datetime.now(timezone.utc).isoformat()
    def status(state, **kw):
        record = dict(state=state, time=stamp(), pid=os.getpid(), **kw)
        temporary = args.runtime / 'status.tmp'
        temporary.write_text(json.dumps(record, indent=2) + '\n')
        temporary.replace(args.runtime / 'status.json')
        with (args.runtime / 'checks.jsonl').open('a') as f:
            f.write(json.dumps(record) + '\n')
        print(json.dumps(record), flush=True)
    def call(command, timeout=120):
        p = subprocess.run(command, env=env, capture_output=True, text=True, timeout=timeout)
        if p.returncode:
            raise RuntimeError((p.stdout + p.stderr)[-6000:])
        return p.stdout
    def oci(*command):
        output = call(cli + list(command), 45)
        return json.loads(output)['data'] if output.strip() else []
    def terraform(*command):
        output = call(tf + list(command), 900)
        with (args.runtime / 'terraform.log').open('a') as f:
            f.write(output)
        return output
    def plan(ad, enabled, name):
        destination = args.runtime / (name + '.tfplan')
        terraform('plan', '-input=false', '-no-color', '-lock-timeout=10s', '-var=availability_domain=' + ad, '-var=instance_enabled=' + str(enabled).lower(), '-out=' + str(destination))
        document = json.loads(call(tf + ['show', '-json', str(destination)]))
        validate_plan(document)
        return destination
    try:
        status('PREPARING')
        subscriptions = oci('iam', 'region-subscription', 'list', '--tenancy-id', c['tenancy'])
        if not any(x['region-name'] == 'us-ashburn-1' and x['is-home-region'] for x in subscriptions):
            raise RuntimeError('Ashburn must be the tenancy home region.')
        for name in ['standard-a1-core-regional-count', 'standard-a1-memory-regional-count']:
            usage = oci('limits', 'resource-availability', 'get', '--compartment-id', c['tenancy'], '--service-name', 'compute', '--limit-name', name)
            if usage['used'] != 0:
                raise RuntimeError('A1 usage is no longer zero; review before launching another instance.')
        # Refuse to silently ignore child-compartment usage or pre-existing storage.
        compartments = oci('iam', 'compartment', 'list', '--compartment-id', c['tenancy'], '--compartment-id-in-subtree', 'true', '--access-level', 'ANY', '--all')
        if any(x['lifecycle-state'] == 'ACTIVE' for x in compartments):
            raise RuntimeError('Child compartments exist; review their storage before automatic provisioning.')
        domains = [x['name'] for x in oci('iam', 'availability-domain', 'list', '--compartment-id', c['tenancy'])]
        storage = oci('bv', 'volume', 'list', '--compartment-id', c['tenancy'], '--all')
        for ad in domains:
            storage += oci('bv', 'boot-volume', 'list', '--compartment-id', c['tenancy'], '--availability-domain', ad, '--all')
        if sum(x['size-in-gbs'] for x in storage if x['lifecycle-state'] not in ['TERMINATED', 'TERMINATING']) + 50 > 200:
            raise RuntimeError('Boot disk would exceed the 200-GB shared free storage allowance.')
        terraform('init', '-input=false', '-no-color', '-reconfigure', '-backend-config=path=' + str(args.runtime / 'terraform.tfstate'))
        terraform('validate', '-no-color')
        network_plan = plan(domains[0], False, 'network')
        terraform('apply', '-input=false', '-no-color', str(network_plan))
        plans = {ad: plan(ad, True, 'launch-' + ad.split(':')[-1]) for ad in domains}
        status('READY', domains=domains)
        if args.prepare_only:
            return
        deadline = time.monotonic() + args.duration
        shape = json.dumps([dict(instanceShape='VM.Standard.A1.Flex', instanceShapeConfig=dict(ocpus=2, memoryInGBs=12))])
        def capacity(ad):
            try:
                data = oci('compute', 'compute-capacity-report', 'create', '--compartment-id', c['tenancy'], '--availability-domain', ad, '--shape-availabilities', shape)
                return dict(domain=ad, status=data['shape-availabilities'][0]['availability-status'])
            except Exception as e:
                return dict(domain=ad, status='ERROR', error=str(e))
        while time.monotonic() < deadline:
            tick = time.monotonic()
            with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
                results = list(pool.map(capacity, domains))
            status('WATCHING', results=results, deadline_seconds_remaining=max(0, int(deadline-time.monotonic())))
            for result in results:
                if result['status'] != 'AVAILABLE' or time.monotonic() >= deadline:
                    continue
                ad = result['domain']
                status('LAUNCHING', domain=ad)
                try:
                    terraform('apply', '-input=false', '-no-color', str(plans[ad]))
                except Exception as e:
                    # Stop on any apply failure: it may have created an instance despite
                    # a timeout. Never race another domain and accidentally create two.
                    status('APPLY_FAILED_REVIEW_REQUIRED', domain=ad, error=str(e))
                    return
                outputs = json.loads(terraform('output', '-json'))
                status('PROVISIONED', domain=ad, outputs=outputs)
                return
            time.sleep(max(0, min(args.interval - (time.monotonic()-tick), deadline-time.monotonic())))
        status('EXPIRED', message='No capacity found; prepared network remains in Terraform state.')
    except Exception as e:
        status('ERROR', error=str(e))
        raise


if __name__ == '__main__':
    main()
