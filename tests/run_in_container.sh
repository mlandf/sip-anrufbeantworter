#!/bin/sh
# Run the tests inside the running container, next to the productive app but with
# their own code copy, database, directories and ports.
#   tests/run_in_container.sh user@host [container]
set -eu
host=$1
container=${2:-sip_anrufbeantworter}
cd "$(dirname "$0")/.."
COPYFILE_DISABLE=1 tar cf - --exclude=__pycache__ app tests |
  ssh "$host" "sudo docker exec -i $container sh -c 'rm -rf /tmp/apptest && mkdir /tmp/apptest && tar xf - -C /tmp/apptest'"
ssh "$host" "sudo docker exec -w /tmp/apptest -e PYTHONPATH=/tmp/apptest $container timeout 600 python -W ignore -m unittest discover -s tests -t . -v"
