# Pi-hole

Pi-hole is the DNS server of the network, with a secondary on polyxo that keeps the same settings, see [Secondary Pi-hole](#secondary-pi-hole). The chart wraps the [pihole-kubernetes](https://github.com/MoJo2600/pihole-kubernetes) chart and keeps its data in an `emptyDir`, so everything has to come from the values and the options below.

Create the `admin-password` secret with:

```sh
kubectl create secret generic admin-password \
  -n pihole \
  --from-literal=password=password
```

Install/upgrade with:

```sh
helm upgrade --install --atomic --timeout 15m --dependency-update -n pihole --set pihole.ingressHost=<host> --set pihole.serviceDns.loadBalancerIPv6=<IPv6 address> --set-string "pihole.ftl.dns_cnameRecords=<name>\,<target>;<name>\,<target>" pihole pihole
```

- `pihole.ftl.dns_cnameRecords`: the CNAME records, as `name,target` pairs separated by `;`. Use `--set-string`, and escape the commas as `\,`, as Helm splits a `--set` and a `--set-string` at a comma. Leave it out to have no CNAME records.
- `pihole.ftl.dns_hosts`: the local DNS records, `192.168.1.250 pandora.lan` in [values.yaml](values.yaml).
- `pihole.ftl.dns_revServers`: the reverse DNS servers, `true,<subnet>,<router address>[,<domain>]` entries separated by `;`, so that the Pi-hole resolves the names of the clients on the router. The optional domain, `lan` for the IPv4 entries in the file, also sends the lookups of that domain to the router. The IPv6 entries need no domain. [values.yaml](values.yaml) has the IPv4 subnets of the DHCP networks and of the WireGuard tunnel, whose peers have static DNS entries on the router. Your IPv6 subnets are not in the file, as the prefix is personal and can change. A Helm value is one string, so to add them pass the whole list with `--set-string`, the entries of the file followed by yours, with the commas escaped as `\,`:

  ```sh
  --set-string "pihole.ftl.dns_revServers=true\,192.168.1.0/24\,192.168.1.1\,lan;true\,<IPv6 subnet>\,<router IPv6 address>"
  ```

  The [workflow](../.github/workflows/install-pihole.yml) takes the IPv4 entries from `values.yaml` and appends the secret `PIHOLE_REV_SERVERS_IPV6`, in the form `true,<subnet>,<router IPv6 address>;true,<subnet>,<router IPv6 address>`. Leave the secret empty or unset to have no IPv6 entries. Use the router address on the network of the node that runs the Pi-hole, as the node masquerades the traffic of its pods with an address of that network. A node with a leg on two networks does not get replies from the router address of the other one, because the reply takes a different path. Here the node is on vlan10, so the secret names the router address of vlan10 for every subnet. For the secondary, set `pihole_rev_servers_ipv6` in the Ansible inventory, with a router address that polyxo can reach.

- `pihole.ftl.resolver_refreshNames`: `ALL` in [values.yaml](values.yaml), so that the Pi-hole repeats the lookup of the name of every client once an hour, IPv6 clients included. By default it does that for IPv4 clients only, so an IPv6 client keeps the first name it got, such as `….fixed6.kpn.net`, until the Pi-hole restarts.

## Secondary Pi-hole

The `pihole-podman` role of the [Ansible playbooks](../ansible/README.md#secondary-pi-hole-pihole) runs a second Pi-hole on polyxo. Its image, upstream DNS servers, time zone and FTL settings come from [values.yaml](values.yaml), so they cannot drift. [nebula-sync](https://github.com/lovelaze/nebula-sync) copies the rest from this Pi-hole to it, table by table and section by section, not with a full Teleporter sync: the groups, adlists, allow and deny lists, clients, DHCP leases, and the settings of `pihole.toml` (the sections dns, dhcp, ntp, resolver, database, misc and debug), so also the CNAME and host records above. The keys in `pihole.nebulaSync.configExclude` are left out, as the secondary sets them from its environment and they differ there (`dns.listeningMode`, `dns.revServers`, `dns.interface` and `misc.dnsmasq_lines`). Gravity runs on the secondary afterwards.

nebula-sync runs in this chart and is on by default (`pihole.nebulaSync.enabled`). It logs in to both Pi-holes with an application password instead of the admin password, so a leaked sync secret cannot change the admin password.

Do the first install of the chart with nebula-sync disabled, by adding `--set pihole.nebulaSync.enabled=false` to the install command: the application password in step 1 can only be made on a running Pi-hole, and the secrets of steps 1 and 4 and the secondary have to exist before nebula-sync can start. Leave the flag out again once everything is in place. Without a secondary, keep the flag on every install.

1. Create the application password. Pi-hole keeps only its hash and shows the password once, so an existing one cannot be read back, and this creates a new one. [get-app-password.sh](bin/get-app-password.sh) does not depend on Kubernetes, it needs only `curl` and `jq`. It takes the address of any Pi-hole, logs in with the admin password from `PIHOLE_PASSWORD` (or asks for it) and prints the new password and its hash as JSON. `-p` prints only the password, `-H` only the hash, and `-k` accepts a self-signed certificate:

   ```sh
   PIHOLE_PASSWORD=<admin password> ./pihole/bin/get-app-password.sh http://<address of the Pi-hole>
   ```

   For this chart, forward the web port in a second terminal, `kubectl port-forward -n pihole svc/pihole-web 8080:80`, and store the result in the secret `pihole-app-password`:

   ```sh
   APP=$(PIHOLE_PASSWORD=$(kubectl get secret admin-password -n pihole -o jsonpath='{.data.password}' | base64 -d) ./pihole/bin/get-app-password.sh http://localhost:8080) && kubectl create secret generic pihole-app-password -n pihole \
     --from-file=password=<(jq -j .password <<<"$APP") --from-file=hash=<(jq -j .hash <<<"$APP") --dry-run=client -o yaml | kubectl apply -f -; unset APP
   ```

2. Make it persistent. The Pi-hole of this chart keeps its settings in an `emptyDir`, so a hash set in the web interface is gone after a restart. The chart reads the hash from the secret into `FTLCONF_webserver_api_app_pwhash` on every start. Run the install command above, or restart the pod (`kubectl rollout restart deploy/pihole -n pihole`) if only the secret changed. The secret is optional, without it there is no application password.
3. Give the secondary the same hash: run the `pihole` play of the Ansible playbooks, which reads it from the secret `pihole-app-password` with `kubectl` on the machine that runs Ansible (or set `pihole_app_pwhash` there, see the [Ansible README](../ansible/README.md#secondary-pi-hole-pihole)). The role also turns on `webserver.api.app_sudo` there, which nebula-sync needs on the secondary to import the settings. Without it the import is refused with a 403. The primary only exports and does not need it.
4. Create the secret for nebula-sync with the address and the application password of each Pi-hole, in the form `address|password`, and only then run the install command without `--set pihole.nebulaSync.enabled=false`. The install command waits for the pods (`--atomic`), so without the secret the nebula-sync pod cannot start, the upgrade times out and is rolled back:

   ```sh
   APP_PASSWORD=$(kubectl get secret pihole-app-password -n pihole -o jsonpath='{.data.password}' | base64 -d) && kubectl create secret generic nebula-sync -n pihole \
     --from-file=primary=<(printf 'http://pihole-web|%s' "$APP_PASSWORD") \
     --from-file=replicas=<(printf 'https://<address of polyxo>:8443|%s' "$APP_PASSWORD"); unset APP_PASSWORD
   ```

   With `pihole_macvlan` on polyxo, the address of the replica is `https://<pihole_ipv4>`, without the port.

   To change the secret, for example the address of the replica, create it again as below. It replaces both keys, so give both. With Reloader installed nebula-sync restarts and syncs by itself, without it restart it with `kubectl rollout restart deploy/nebula-sync -n pihole`:

   ```sh
   APP_PASSWORD=$(kubectl get secret pihole-app-password -n pihole -o jsonpath='{.data.password}' | base64 -d) && kubectl create secret generic nebula-sync -n pihole \
     --from-file=primary=<(printf 'http://pihole-web|%s' "$APP_PASSWORD") \
     --from-file=replicas=<(printf 'https://<new address of polyxo>|%s' "$APP_PASSWORD") \
     --dry-run=client -o yaml | kubectl apply -f -; unset APP_PASSWORD
   ```

To replace the application password, run the script again and repeat the steps. The sync fails until the Pi-holes and the nebula-sync secret all have the new one. Generating a password also ends the sessions that are open.

- **Schedule:** `pihole.nebulaSync.schedule`, a cron expression, every 15 minutes by default. Read the result with `kubectl logs -n pihole deploy/nebula-sync`.
- **Gravity:** gravity downloads all adlists again and rebuilds the blocklist database, which takes minutes on each Pi-hole, so the scheduled syncs do not run it. It is only needed when the set of adlists changes, because the domain, group and client tables take effect without it. The `nebula-sync-gravity` init container does a full sync with gravity on the primary and the replicas every time the pod starts: after the first enable, after an upgrade that changes the values and after a restart. Between those, each Pi-hole refreshes its lists once a week with its own cron job (Sunday 03:38 on the primary). An adlist that you add in the web interface of the primary reaches the secondary at the next sync, but is only built there at the next restart of nebula-sync or the weekly run. The pod is not ready until the init container is done, which is why the install command has `--timeout 15m`, as the default 5 minutes can be too short when the Pi-hole of the same upgrade is still building its own blocklist.
- **Run it now:** nebula-sync syncs when it starts and then on the schedule, so restart it to sync right away, and follow the result in the log. When the first sync fails it exits and Kubernetes starts it again with a growing delay, for example while a Pi-hole is still starting:

  ```sh
  kubectl rollout restart deploy/nebula-sync -n pihole && kubectl logs -n pihole deploy/nebula-sync --follow
  ```

- **After an upgrade:** [Reloader](../reloader/README.md) restarts nebula-sync, and so syncs with gravity, when the values of this chart change (the ConfigMap `nebula-sync-trigger` holds a hash of them, with the chart version and the version of the Pi-hole dependency) and when the secrets `nebula-sync` or `pihole-app-password` change. Without Reloader installed the annotations do nothing, and the schedule still syncs. The restart starts while the Pi-hole of the upgrade is still coming up, so the first attempts can fail and are retried.
- **One way:** this Pi-hole is the primary. Changes made on the secondary are overwritten, and while this Pi-hole is down the secondary keeps its last state.
- **Not copied:** dnsmasq files in `/etc/dnsmasq.d` are not copied to the secondary. That is why the CNAME and host records are settings.
- **Environment:** a setting that is passed to a container as an environment variable is read-only there, and a sync that tries to change it fails with status 400. The role leaves `dns_cnameRecords` and `dns_hosts` out of the environment of the secondary, so that the copy can set them. Do the same with a setting that you want copied. Settings that must differ on the secondary stay in its environment and are listed in `pihole.nebulaSync.configExclude`: `dns.listeningMode` (`all` with macvlan), `dns.revServers` (its IPv6 entries use a router address that polyxo can reach), `dns.interface` and `misc.dnsmasq_lines` (its listen addresses). Add a key there when the secondary gets another setting from its environment that differs from this Pi-hole. After you change `dns_revServers` on this Pi-hole, run the `pihole` play of the Ansible playbooks as well.
- **Clients:** point the DNS servers of the DHCP networks to both Pi-holes, this one on its `serviceDns.loadBalancerIP` and the secondary on the address of polyxo (`pihole_ipv4` with macvlan).
