#!/bin/sh
# Runs in the "backup" container. The claim files are not in the dump: they never change, and
# stay in the "files" volume. A disk snapshot covers both.
while true; do
	name="claims-$(date -u +%Y%m%dT%H%M%SZ).dump"
	# Written under another name first, so a broken dump is never taken for a good one.
	if pg_dump --format=custom --file=/backups/unfinished && mv /backups/unfinished "/backups/$name"; then
		echo "saved $name"
		find /backups -name 'claims-*.dump' -mtime +7 -delete
		sleep 86400
	else
		echo "backup failed, trying again in 5 minutes" >&2
		sleep 300
	fi
done
