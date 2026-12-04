#!/usr/bin/env python3
"""Install the free-tier watcher as a persistent macOS user service."""
import argparse
import os
from pathlib import Path
import plistlib
import shutil
import subprocess


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', required=True, type=Path)
    p.add_argument('--runtime', required=True, type=Path)
    p.add_argument('--ssh-public-key', required=True, type=Path)
    p.add_argument('--ssh-cidr', required=True)
    p.add_argument('--label', default='local.oracle-free-capacity')
    args = p.parse_args()
    os.umask(0o077)
    runtime = args.runtime.resolve()
    runtime.mkdir(mode=0o700, parents=True, exist_ok=True)
    if '/' in args.label or not args.label:
        p.error('Label must be a nonempty service name, without slashes.')
    tools = {name: shutil.which(name) for name in ['python3', 'terraform', 'oci']}
    if not all(tools.values()):
        p.error('Python, Terraform, and OCI CLI must all be on PATH.')
    config = runtime / 'oci-config'
    if args.config.resolve() != config:
        config.write_bytes(args.config.read_bytes())
    config.chmod(0o600)
    stack = Path(__file__).resolve().parent
    service = 'gui/' + str(os.getuid()) + '/' + args.label
    probe = subprocess.run(['launchctl', 'print', service], capture_output=True)
    if probe.returncode == 0:
        raise RuntimeError('Unload the existing service before replacing it, after checking no apply is running.')
    paths = list(dict.fromkeys([str(Path(v).parent) for v in tools.values()] + ['/usr/bin', '/bin', '/usr/sbin', '/sbin', '/opt/homebrew/bin']))
    plist = {
        'Label': args.label,
        'ProgramArguments': ['/usr/bin/caffeinate', '-i', tools['python3'], str(stack / 'watch.py'),
                             '--config', str(config), '--runtime', str(runtime),
                             '--ssh-public-key', str(args.ssh_public_key.resolve()),
                             '--ssh-cidr', args.ssh_cidr, '--duration', '0', '--interval', '60'],
        'WorkingDirectory': str(stack),
        'EnvironmentVariables': {'PATH': ':'.join(paths)},
        'RunAtLoad': True,
        'KeepAlive': {'SuccessfulExit': False},
        'ThrottleInterval': 300,
        'StandardOutPath': '/dev/null',
        'StandardErrorPath': '/dev/null',
    }
    folder = Path.home() / 'Library' / 'LaunchAgents'
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / (args.label + '.plist')
    path.write_bytes(plistlib.dumps(plist))
    path.chmod(0o600)
    subprocess.run(['launchctl', 'bootstrap', 'gui/' + str(os.getuid()), str(path)], check=True)
    print('Installed ' + service + '. No deadline; resumes at login; restarts unexpected failures.')
    print('Stops on completion or an uncertain launch requiring review. Status: ' + str(runtime / 'status.json'))


if __name__ == '__main__':
    main()
