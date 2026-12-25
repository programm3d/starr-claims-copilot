#!/usr/bin/env bash
# Installs the copilot on a fresh Ubuntu server. Safe to run again: it then updates the code and
# keeps every password.
#
#   bash setup.sh claims.example.org
#
# The name must already point to this server, and ports 80 and 443 must be open.
set -euo pipefail

domain=${1:?usage: bash setup.sh <domain>}
folder=${APP_DIR:-$HOME/starr-claims-copilot}
repo=${REPO_URL:-https://github.com/programm3d/starr-claims-copilot.git}

if [[ ! $domain =~ ^[A-Za-z0-9.-]+$ ]]; then
	echo "Give only the name, without https:// or a path." >&2
	exit 1
fi

if ! command -v docker >/dev/null; then
	# From Docker's own package source, as in docs.docker.com/engine/install/ubuntu
	sudo apt-get update -q
	sudo apt-get install -yq ca-certificates curl git
	sudo install -m 0755 -d /etc/apt/keyrings
	sudo curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
	# shellcheck source=/dev/null
	. /etc/os-release
	echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $VERSION_CODENAME stable" |
		sudo tee /etc/apt/sources.list.d/docker.list >/dev/null
	sudo apt-get update -q
	sudo apt-get install -yq docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
	sudo systemctl enable --now docker # so everything returns after a reboot
fi

# Room for the build on a server with 4 GB.
if [[ -z $(swapon --show 2>/dev/null) && ! -e /swapfile ]]; then
	sudo fallocate -l 2G /swapfile
	sudo chmod 600 /swapfile
	sudo mkswap /swapfile >/dev/null
	sudo swapon /swapfile
	echo "/swapfile none swap sw 0 0" | sudo tee -a /etc/fstab >/dev/null
fi

if [[ -d $folder/.git ]]; then
	git -C "$folder" pull --ff-only
else
	git clone "$repo" "$folder"
fi
cd "$folder"

if [[ ! -e .env ]]; then
	(
		umask 077
		grep -vE '^(COMPOSE_FILE|SITE_DOMAIN|DB_PASSWORD|SESSION_SECRET|APP_ENV|DATABASE_URL|PUBLIC_BASE_URL|EVAL_HOOK_ENABLED)=' .env.example >.env
		cat >>.env <<-END

			# Written by deploy/setup.sh. DB_PASSWORD is fixed once the database exists.
			COMPOSE_FILE=compose.yaml:deploy/compose.prod.yaml
			SITE_DOMAIN=$domain
			DB_PASSWORD=$(openssl rand -hex 24)
			SESSION_SECRET=$(openssl rand -hex 32)
			EVAL_HOOK_ENABLED=true
		END
	)
else
	sed -i "s/^SITE_DOMAIN=.*/SITE_DOMAIN=$domain/" .env
fi

sudo docker compose up --build --wait --remove-orphans
sudo docker image prune -f >/dev/null

cat <<END

Running at https://$domain (the certificate can take a minute).

Create an officer login; the password is shown once:
  cd $folder && sudo docker compose exec api python -m app.users officer1 "First Officer"

To add the second reader, edit LLM_PROVIDER, LLM_MODEL and the key in $folder/.env, then:
  cd $folder && sudo docker compose up -d --wait
END
