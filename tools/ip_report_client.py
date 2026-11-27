#!/usr/bin/env python3
"""Optional bounded heartbeat client for an existing compatible IP receiver."""
import argparse
import socket
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--receiver', required=True, help='Receiver origin, e.g. http://receiver.example.org:8578')
    parser.add_argument('--hostname', default=socket.gethostname(), help='Pre-registered report name')
    parser.add_argument('--update', action='store_true', help='Send update instead of echo')
    args = parser.parse_args()
    origin = urlsplit(args.receiver)
    if origin.scheme not in {'http', 'https'} or not origin.hostname or origin.username or origin.query or origin.fragment or origin.path.rstrip('/'):
        parser.error('Receiver must be an http(s) origin without credentials or path')
    route = '/update' if args.update else '/echo'
    url = args.receiver.rstrip('/') + route + '?' + urlencode({'hostName': args.hostname})
    with urlopen(Request(url, data=b'', method='POST'), timeout=10) as response:
        if not 200 <= response.status < 300:
            raise SystemExit(f'Receiver returned HTTP {response.status}')
        print(f'{args.hostname}: HTTP {response.status}')


if __name__ == '__main__':
    main()
