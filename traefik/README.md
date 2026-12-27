# Traefik

Create a users file with:

```sh
htpasswd -c users username
```

Create the kubernetes secret containing the users file with:

```sh
kubectl create secret generic basic-auth-users -n traefik --from-file=users
```

Install or upgrade with:

```sh
helm upgrade --install --atomic -n traefik --set "traefik.ingressRoute.dashboard.matchRule=Host(\`<host>\`) && (PathPrefix(\`/dashboard\`) || PathPrefix(\`/api\`))" --set global.ingressHost=<host> --set "global.legacyUrls={<host>,<host>}" traefik traefik
```

## Podman provider

Optional. Traefik reads the routes of the containers of a remote Podman host with the Redis provider. [traefik-kop](../ansible/README.md#routes-from-maia-to-polyxo-traefik-kop) on the Podman host publishes them to a Redis there, and the `podman-tunnel` sidecar listens on `127.0.0.1:6379`, which only the containers of the Traefik pod can reach, and passes every connection over SSH to that Redis. The SSH key on the host only runs a forced `socat` to the Redis on the loopback address, so it gives no shell, no port forwarding and no access to the Podman socket. The Traefik image has no SSH client, which is why the tunnel runs in a sidecar.

Without the Podman values nothing of this is deployed. To enable it, fetch the private key of the tunnel and the host key of the Podman host as described below, and add the following to the install command above:

```sh
-f values-podman.yaml --set global.podman.host=<podman-host> --set global.podman.user=<podman-user> --set global.podman.redisPassword=<password of Redis> --set "global.podman.knownHosts=$(ssh-keyscan -t ed25519 <podman-host> 2>/dev/null)" --set-file global.podman.sshKey=$HOME/.ssh/traefik_podman_id_ed25519
```

- [values-podman.yaml](values-podman.yaml): sets `global.podman.enabled`, adds the sidecar, the Redis provider arguments and the password from the secret. Rendering fails if `host`, `user`, `knownHosts`, `sshKey` or `redisPassword` is missing.
- `global.podman.host` and `global.podman.user`: SSH host and user of the Podman host. The address that the key reaches is set by `ssh_tunnel_remote_target` in the [ssh-tunnel role](../ansible/roles/ssh-tunnel/defaults/main.yml).
- `global.podman.knownHosts`: the `known_hosts` line of the Podman host, which the sidecar needs to accept the host, as it checks the host key strictly. Get it with `ssh-keyscan -t ed25519 <podman-host>`. The `2>/dev/null` hides the comment line that `ssh-keyscan` prints, so only the key line is passed. It trusts whatever key answers, so compare the fingerprint first: run `ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub` on the Podman host and `ssh-keyscan -t ed25519 <podman-host> | ssh-keygen -lf -` on your machine. To check it once and pass it from a file, save the output of `ssh-keyscan` and use `--set-file global.podman.knownHosts=<file>`.
- `global.podman.sshKey`: the private key of the tunnel, stored in the `traefik-podman-ssh` secret. Create and fetch it with `ansible-playbook -K maia.yml --tags ssh-tunnel` from the `ansible` directory, see [Tunnel key](../ansible/README.md#tunnel-key). The role writes it to `~/.ssh/traefik_podman_id_ed25519` on the machine that runs Ansible, with mode `0600`. Pass it with `--set-file`, not `--set`, so the file is read as it is, with its newlines. If the key changes, run the install command again.
- `global.podman.redisPassword`: the password of the Redis, `traefik_kop_redis_password` of the `traefik-kop` role. It is stored in the same secret and passed to the argument `--providers.redis.password` through the environment variable `PODMAN_REDIS_PASSWORD`, so the pod spec holds a reference and not the password.
- Containers are only exposed when they have the label `<prefix>.traefik.enable=true`, with the prefix of traefik-kop (`kop.maia` by default). Labels without the prefix are for the Traefik of the Podman host.
- The containers get routable addresses on the `podman1` network of the rootful Podman on the Podman host. Maia reaches them through the static routes of `network_routes` in its network group variables and the forwarding that the `podman` role enables, see [Routes on maia](../ansible/README.md#routes-on-maia). A container served by maia needs the labels `<prefix>.traefik.docker.network=podman1` and `<prefix>.traefik.http.services.<name>.loadbalancer.server.port`, see the [whoami-podman role](../ansible/roles/whoami-podman/templates/docker-compose.yml.j2) for an example.

## Passthrough to the Podman host

Optional. Hosts that are not containers, such as a VM, have no labels to discover. A container host that polyxo terminates needs no entry here, as traefik-kop publishes its passthrough route, see [Routes from maia to polyxo](../ansible/README.md#routes-from-maia-to-polyxo-traefik-kop). Their route and certificate are on polyxo's Traefik, see [Routes to VMs](../ansible/README.md#routes-to-vms). Maia passes the TLS connection for the hosts in `global.podman.hosts` through to that Traefik without terminating it, like the legacy Traefik, so there is one certificate per host and the hosts keep working when maia is down, as polyxo answers on the floating address then. Add to the install command above:

```sh
--set "global.podman.hosts={<host>,<host>}"
```

- The connection goes to `global.podman.host`, which has to be the address of polyxo itself, not the floating address, otherwise maia would send the traffic to itself while it holds that address. It has to be an IPv4 address or a DNS name, as an `ExternalName` Service does not accept an IPv6 address. IPv6 clients still work, as they connect to the IPv6 floating address and only this connection from maia to polyxo uses IPv4.
- `--set` replaces the whole list, so pass every host each time. Both values empty (the default) deploy nothing.
- `global.podman.targets`: the target that [ExternalDNS](../external-dns/README.md) points the hosts to, set as the annotation `external-dns.kubernetes.io/target` of the route. Use the base name that has the A and AAAA records, `--set global.podman.targets=<base name>`, which gives a CNAME record per host. Addresses also work, as a list of the public IPv4 address and the IPv6 floating address, which gives A and AAAA records per host. Empty (the default) adds no annotation.
- Remove the hosts from `global.legacyUrls`, as the legacy route would also match them.
- Because maia uses TLS passthrough, it cannot inspect the connection or add headers. Polyxo sees maia's address as the peer and only preserves forwarded headers from an upstream proxy (or accepts PROXY Protocol) if maia's address is trusted via `traefik_trusted_proxy_ips`; see [Routes to VMs](../ansible/README.md#routes-to-vms).

## Floating address

The `keepalived` role floats an IPv4 and an IPv6 address (the VIPs) between maia and polyxo, see [Floating address](../ansible/README.md#floating-address-keepalived). Polyxo's Traefik accepts traffic for them as soon as they are on polyxo. Maia's Traefik is a LoadBalancer service, so the VIPs are set as `externalIPs` in the `service.spec` of [values.yaml](values.yaml). The IPv4 VIP is in the file, and has to be the `keepalived_vip` of the Ansible inventory. The IPv6 VIP is a public address, so it is not in the file: add both addresses to the install command above, as `--set` replaces the whole list of the values:

```sh
--set "traefik.service.spec.externalIPs={<IPv4 VIP>,<IPv6 VIP>}"
```

The IPv6 VIP is the `keepalived_vip6` of the inventory, an address in the public prefix of `eth0`. The `type: LoadBalancer` of the chart stays, as Helm merges the `spec` value.

While no host holds a VIP, nothing answers for that address and everything that points to it is unreachable. Traefik stays reachable on its load balancer addresses. Check that maia answers on the VIP while it holds it, for example with `curl -k --resolve <host>:443:<IPv4 VIP> https://<host>/`. Cilium reports external IPs as enabled on this cluster (`cilium-dbg status --verbose`), but I have not tested traffic to a VIP on maia's `eth0`.
