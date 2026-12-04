#!/usr/bin/env python3
"""Watch Ashburn and provision the published free A1 plus two Micro allocations."""
import argparse
import concurrent.futures
import configparser
from datetime import datetime, timezone
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import shutil
import subprocess
import time

A1 = 'VM.Standard.A1.Flex'
MICRO = 'VM.Standard.E2.1.Micro'


def validate_plan(document):
    """Allow only explicit free-tier creates, with at most one VM per apply."""
    network = {'oci_core_vcn', 'oci_core_internet_gateway', 'oci_core_route_table',
               'oci_core_security_list', 'oci_core_subnet'}
    creates = 0
    for change in document.get('resource_changes', []):
        actions = change['change']['actions']
        if change['mode'] == 'data' or actions == ['no-op']:
            continue
        if actions != ['create']:
            raise RuntimeError('Refusing update/delete/replacement: ' + change['address'])
        if change['type'] in network:
            continue
        if change['type'] != 'oci_core_instance':
            raise RuntimeError('Unexpected resource: ' + change['address'])
        creates += 1
        after = change['change']['after']
        source = after['source_details'][0]
        shape = after['shape']
        valid = False
        if shape == A1 and change['address'] == 'oci_core_instance.site[0]':
            config = after['shape_config'][0]
            valid = config['ocpus'] == 2 and config['memory_in_gbs'] == 12 and int(source['boot_volume_size_in_gbs']) == 100
        if shape == MICRO and change['address'] in ['oci_core_instance.micro[0]', 'oci_core_instance.micro[1]']:
            valid = not after.get('shape_config') and int(source['boot_volume_size_in_gbs']) == 50
        if not valid or int(source.get('boot_volume_vpus_per_gb', 10)) != 10:
            raise RuntimeError('Instance is outside the fixed free-tier allocation.')
    if creates > 1:
        raise RuntimeError('Only one VM launch per apply is permitted.')


def fleet_from_state(document):
    fleet = {'a1_domain': None, 'micro_domain': None, 'micro_count': 0, 'ids': set()}
    for resource in document.get('resources', []):
        if resource['mode'] != 'managed' or resource['type'] != 'oci_core_instance':
            continue
        for instance in resource['instances']:
            if instance.get('status') == 'tainted':
                raise RuntimeError('Tainted instance requires manual review.')
            attributes = instance['attributes']
            fleet['ids'].add(attributes['id'])
            if resource['name'] == 'site':
                fleet['a1_domain'] = attributes['availability_domain']
            elif resource['name'] == 'micro':
                fleet['micro_domain'] = attributes['availability_domain']
                fleet['micro_count'] += 1
            else:
                raise RuntimeError('Unexpected instance in state.')
    return fleet


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', required=True, type=Path)
    parser.add_argument('--runtime', required=True, type=Path)
    parser.add_argument('--ssh-public-key', required=True, type=Path)
    parser.add_argument('--ssh-cidr', required=True)
    parser.add_argument('--duration', type=int, default=86400)
    parser.add_argument('--interval', type=int, default=60)
    parser.add_argument('--prepare-only', action='store_true')
    args = parser.parse_args()
    if args.duration < 0 or args.interval < 30:
        parser.error('Duration must be nonnegative (0 means no deadline); interval must be at least 30 seconds.')
    cidr = ipaddress.ip_network(args.ssh_cidr)
    if cidr.version != 4 or cidr.prefixlen != 32:
        parser.error('SSH requires one IPv4 address (/32).')
    os.umask(0o077)
    runtime = args.runtime.resolve()
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    lock = (runtime / 'watch.lock').open('w')
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    config = configparser.ConfigParser()
    config.read(args.config)
    c = config['DEFAULT']
    if c['region'] != 'us-ashburn-1':
        raise RuntimeError('Only Ashburn is supported by this stack.')
    env = os.environ.copy()
    env.update(OCI_CLI_SUPPRESS_FILE_PERMISSIONS_WARNING='True', TF_IN_AUTOMATION='1')
    for variable, key in [('tenancy_ocid', 'tenancy'), ('user_ocid', 'user'), ('fingerprint', 'fingerprint'), ('private_key_path', 'key_file')]:
        env['TF_VAR_' + variable] = c[key]
    env['TF_VAR_ssh_public_key_path'] = str(args.ssh_public_key.resolve())
    env['TF_VAR_ssh_cidr'] = args.ssh_cidr
    stack = Path(__file__).resolve().parent
    tf = [shutil.which('terraform'), '-chdir=' + str(stack)]
    cli = [shutil.which('oci'), '--config-file', str(args.config.resolve()), '--region', 'us-ashburn-1', '--no-retry', '--connection-timeout', '10', '--read-timeout', '20']
    state_path = runtime / 'terraform.tfstate'
    def fleet():
        return fleet_from_state(json.loads(state_path.read_text()) if state_path.exists() else {})
    def stamp():
        return datetime.now(timezone.utc).isoformat()
    def append_log(path, text):
        if path.exists() and path.stat().st_size > 8 * 1024 * 1024:
            path.replace(path.with_name(path.name + '.1'))
        with path.open('a') as f:
            f.write(text)
    def status(state, **kw):
        record = dict(state=state, time=stamp(), pid=os.getpid(), **kw)
        tmp = runtime / 'status.tmp'
        tmp.write_text(json.dumps(record, indent=2) + '\n')
        tmp.replace(runtime / 'status.json')
        append_log(runtime / 'checks.jsonl', json.dumps(record) + '\n')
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
        append_log(runtime / 'terraform.log', output)
        return output
    def plan(current, option, name):
        ad, shape = option if option else (domains[0], None)
        a1_domain = current['a1_domain'] or (ad if shape == A1 else domains[0])
        micro_domain = current['micro_domain'] or (ad if shape == MICRO else '')
        count = current['micro_count'] + int(shape == MICRO)
        path = runtime / (name + '.tfplan')
        terraform('plan', '-input=false', '-no-color', '-lock-timeout=10s',
                  '-var=availability_domain=' + a1_domain,
                  '-var=instance_enabled=' + str(bool(current['a1_domain']) or shape == A1).lower(),
                  '-var=micro_availability_domain=' + micro_domain,
                  '-var=micro_count=' + str(count), '-out=' + str(path))
        validate_plan(json.loads(call(tf + ['show', '-json', str(path)])))
        return path
    try:
        if (runtime / 'launch-pending.json').exists():
            status('APPLY_FAILED_REVIEW_REQUIRED', message='An interrupted launch must be reconciled before restarting.')
            return
        status('PREPARING')
        regions = oci('iam', 'region-subscription', 'list', '--tenancy-id', c['tenancy'])
        if not any(x['region-name'] == 'us-ashburn-1' and x['is-home-region'] for x in regions):
            raise RuntimeError('Ashburn must be the tenancy home region.')
        compartments = oci('iam', 'compartment', 'list', '--compartment-id', c['tenancy'], '--compartment-id-in-subtree', 'true', '--access-level', 'ANY', '--all')
        if any(x['lifecycle-state'] == 'ACTIVE' for x in compartments):
            raise RuntimeError('Review child compartments before automatic free-tier provisioning.')
        domains = [x['name'] for x in oci('iam', 'availability-domain', 'list', '--compartment-id', c['tenancy'])]
        current = fleet()
        existing = oci('compute', 'instance', 'list', '--compartment-id', c['tenancy'], '--all')
        for instance in existing:
            if instance['shape'] in [A1, MICRO] and instance['lifecycle-state'] not in ['TERMINATED', 'TERMINATING'] and instance['id'] not in current['ids']:
                raise RuntimeError('Unmanaged free-tier instance requires a usage review.')
        for name, expected in [('standard-a1-core-regional-count', 2 if current['a1_domain'] else 0), ('standard-a1-memory-regional-count', 12 if current['a1_domain'] else 0)]:
            usage = oci('limits', 'resource-availability', 'get', '--compartment-id', c['tenancy'], '--service-name', 'compute', '--limit-name', name)
            if usage['used'] != expected:
                raise RuntimeError('Regional A1 usage differs from Terraform-managed allocation.')
        volumes = oci('bv', 'volume', 'list', '--compartment-id', c['tenancy'], '--all')
        for ad in domains:
            volumes += oci('bv', 'boot-volume', 'list', '--compartment-id', c['tenancy'], '--availability-domain', ad, '--all')
        used_gb = sum(x['size-in-gbs'] for x in volumes if x['lifecycle-state'] not in ['TERMINATED', 'TERMINATING'])
        remaining_gb = (0 if current['a1_domain'] else 100) + (2-current['micro_count'])*50
        if used_gb + remaining_gb > 200:
            raise RuntimeError('Full fleet would exceed 200 GB of free storage.')
        micro_domains = []
        limits = oci('limits', 'value', 'list', '--compartment-id', c['tenancy'], '--service-name', 'compute', '--all')
        for limit in limits:
            if limit['name'] == 'vm-standard-e2-1-micro-count' and limit['value'] >= 2:
                micro_domains.append(limit['availability-domain'])
        terraform('init', '-input=false', '-no-color', '-reconfigure', '-backend-config=path=' + str(state_path))
        terraform('validate', '-no-color')
        terraform('apply', '-input=false', '-no-color', str(plan(current, None, 'network')))
        deadline = time.monotonic() + args.duration if args.duration else float('inf')
        deadline_utc = datetime.fromtimestamp(time.time()+args.duration, timezone.utc).isoformat() if args.duration else None
        def capacity(option):
            ad, shape = option
            request = dict(instanceShape=shape)
            if shape == A1:
                request['instanceShapeConfig'] = dict(ocpus=2, memoryInGBs=12)
            try:
                data = oci('compute', 'compute-capacity-report', 'create', '--compartment-id', c['tenancy'], '--availability-domain', ad, '--shape-availabilities', json.dumps([request]))
                return dict(domain=ad, shape=shape, status=data['shape-availabilities'][0]['availability-status'])
            except Exception as e:
                return dict(domain=ad, shape=shape, status='ERROR', error=str(e))
        while time.monotonic() < deadline:
            current = fleet()
            if current['a1_domain'] and current['micro_count'] == 2:
                status('COMPLETE', outputs=json.loads(terraform('output', '-json')))
                return
            options = []
            if not current['a1_domain']:
                options += [(ad, A1) for ad in domains]
            if current['micro_count'] < 2:
                options += [(ad, MICRO) for ad in ([current['micro_domain']] if current['micro_domain'] else micro_domains)]
            plans = {option: plan(current, option, 'launch-' + option[0].split(':')[-1] + '-' + option[1].split('.')[-1]) for option in options}
            progress = dict(a1_provisioned=bool(current['a1_domain']), micro_provisioned=current['micro_count'])
            status('READY', progress=progress, deadline=deadline_utc)
            if args.prepare_only:
                return
            launched = False
            while time.monotonic() < deadline and not launched:
                tick = time.monotonic()
                with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
                    results = list(pool.map(capacity, options))
                status('WATCHING', progress=progress, results=results, deadline=deadline_utc)
                for result in results:
                    if result['status'] != 'AVAILABLE' or time.monotonic() >= deadline:
                        continue
                    option = (result['domain'], result['shape'])
                    status('LAUNCHING', domain=option[0], shape=option[1], progress=progress)
                    (runtime / 'launch-pending.json').write_text(json.dumps(dict(domain=option[0], shape=option[1], started=stamp())))
                    try:
                        terraform('apply', '-input=false', '-no-color', str(plans[option]))
                    except Exception as e:
                        status('APPLY_FAILED_REVIEW_REQUIRED', domain=option[0], shape=option[1], error=str(e))
                        return
                    (runtime / 'launch-pending.json').unlink()
                    status('PROVISIONED', domain=option[0], shape=option[1], outputs=json.loads(terraform('output', '-json')))
                    launched = True
                    break
                if not launched:
                    time.sleep(max(0, min(args.interval-(time.monotonic()-tick), deadline-time.monotonic())))
        status('EXPIRED', outputs=json.loads(terraform('output', '-json')))
    except Exception as e:
        status('ERROR', error=str(e))
        raise


if __name__ == '__main__':
    main()
