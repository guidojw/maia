# ExternalDNS

[ExternalDNS](https://github.com/kubernetes-sigs/external-dns) creates DNS records for the hosts of the Traefik `IngressRoute` objects of the cluster and for the hosts on the Podman host. It runs with the Cloudflare provider by default. The overlay [values-transip.yaml](values-transip.yaml) switches it to TransIP, for when the zone has moved there.

Only one provider runs per release, as a zone is hosted by one provider. To move from Cloudflare to TransIP, install the same release with the overlay, see [Moving to TransIP](#moving-to-transip).

## Behaviour

- **Sources:** `traefik-proxy`, see [IngressRoutes](#ingressroutes), and `crd`, see [Podman hosts](#podman-hosts).
- **Policy:** `sync`, so records that ExternalDNS owns are deleted when their source goes away. With `upsert-only` nothing is ever deleted.
- **Ownership:** ExternalDNS writes a TXT record next to every record it creates, with the owner `maia` (`txtOwnerId`), and only changes or deletes records that have one. Records that were created by hand have no TXT record and are not touched. Do not change the owner after records exist, as that loses ownership of them.
- **Domain filter:** `external-dns.domainFilters` is required and the chart refuses to render without it, as without it ExternalDNS manages every zone of the account. Pass the zone with `--set`.

## IngressRoutes

The `traefik-proxy` source reads the hosts of `IngressRoute`, `IngressRouteTCP` and `IngressRouteUDP` objects of Traefik. These objects have no address in their status, so every route needs the annotation `external-dns.kubernetes.io/target` with the address or name that the record points to, and without it no record is created. The chart gives ExternalDNS the permission to read the Traefik routes.

Which address the record points to depends on the route, for example the floating address for hosts that clients reach directly, or a name that already resolves. A target can be an address or a host name, so an A, AAAA or CNAME record follows from it.

## Podman hosts

The hosts of the Podman host (polyxo) come from two places:

- **Passthrough hosts**, such as Home Assistant, are `IngressRouteTCP` objects of the [traefik chart](../traefik/README.md#passthrough-to-the-podman-host), so the `traefik-proxy` source reads them. Set `global.podman.targets` on the traefik chart, which adds the `external-dns.kubernetes.io/target` annotation.
- **Container hosts**, such as whoami and the passthrough hosts that [traefik-kop](../ansible/README.md#routes-from-maia-to-polyxo-traefik-kop) publishes, are discovered by Traefik through labels and are no Kubernetes objects, so no source can read them. `global.podman.hosts` lists them and the chart creates a `DNSEndpoint` that the `crd` source reads. With `global.podman.targets`, an A record is created for every IPv4 target, an AAAA record for every IPv6 target and a CNAME record for a name. Hosts without targets fail the render, and both empty (the default) create nothing.

The target is the base name that has the A and AAAA records, see [Base name](#base-name). Every host is then a CNAME to it, and a changed address only has to be updated in that record. Use a single name, as a CNAME record has one target, and pass the same target to both charts. Add to the install command:

```sh
--set "global.podman.hosts={<host>,<host>}" --set "global.podman.targets={<base name>}"
```

Instead of a name, the targets can be addresses that clients connect to, for example the public IPv4 address and the IPv6 floating address, `--set "global.podman.targets={<IPv4 address>,<IPv6 address>}"`. Every host then gets its own A and AAAA records.

- `--set` replaces the whole list, so pass every host each time.
- The `DNSEndpoint` CRD is installed with the chart on the first install only. Helm does not upgrade CRDs.
- The `crd` source also reads every other `DNSEndpoint` of the cluster.
- The hosts have to be in the `external-dns.domainFilters` zone. Hosts outside it are ignored.

## Base name

Optional. ExternalDNS can create the A and AAAA records that the CNAME records of the hosts point to. The chart creates a `DNSEndpoint` for the name, which the `crd` source reads. Add to the install command:

```sh
--set global.base.host=<base name> --set "global.base.addresses={<IPv4 address>,<IPv6 address>}"
```

Then pass the same name as target, `global.podman.targets={<base name>}` or the `external-dns.kubernetes.io/target` annotation of a route.

- The addresses are static. ExternalDNS does not detect the public IPv4 address, so when it changes, update the value and run the install command again.
- Both values empty (the default) create nothing, and setting only one fails the render. The addresses have to be IPv4 or IPv6 addresses.

## Cloudflare

The token needs the permission Zone Read and DNS Edit. With access to all zones that is enough. If the token is limited to one zone, ExternalDNS also needs `--zone-id-filter=<zone id>`, see the [Cloudflare tutorial](https://github.com/kubernetes-sigs/external-dns/blob/master/docs/tutorials/cloudflare.md). New records are not proxied by Cloudflare unless `--cloudflare-proxied` is set or a service has the annotation `external-dns.kubernetes.io/cloudflare-proxied: "true"`.

Create the `cloudflare-api-token` secret with:

```sh
kubectl create secret generic cloudflare-api-token -n external-dns --from-literal=apiToken=<token>
```

Install/upgrade with:

```sh
helm upgrade --install --atomic --dependency-update -n external-dns --set "external-dns.domainFilters={<domain>}" external-dns external-dns
```

To see what it would do first, add `--set "external-dns.extraArgs.dry-run=true"`. It then logs the changes and applies none, and the flag has to be removed afterwards.

## Moving to TransIP

ExternalDNS removed its TransIP provider in v0.22.0, and the chart only has the generic webhook provider. The overlay runs [lion7/external-dns-transip-webhook](https://github.com/lion7/external-dns-transip-webhook) as a sidecar.

The webhook reads the private key from the secret `transip-credentials`, key `privatekey`, which is mounted read-only in `/transip`. Create an API key in the TransIP control panel and save the private key as a file. Then create the `transip-credentials` secret with:

```sh
kubectl create secret generic transip-credentials -n external-dns --from-file=privatekey=<path of the private key>
```

Install/upgrade with the overlay once the zone is hosted at TransIP:

```sh
helm upgrade --install --atomic --dependency-update -n external-dns -f external-dns/values-transip.yaml --set "external-dns.domainFilters={<domain>}" --set "external-dns.provider.webhook.args={--transip-account=<account name>,--domain-filter=<domain>}" external-dns external-dns
```

- The overlay removes the Cloudflare token from the environment, so the secret `cloudflare-api-token` is no longer needed afterwards.
- `--domain-filter` of the webhook limits the zones that the sidecar itself can change. It has to match the domain filter of ExternalDNS.
- The webhook has its own dry run, as the dry run of ExternalDNS does not reach a webhook provider. It logs the changes of the sidecar instead of applying them. Add `--dry-run` to the `args` of the command above, so that `--set` passes all of them, and remove it afterwards:

  ```sh
  --set "external-dns.provider.webhook.args={--transip-account=<account name>,--domain-filter=<domain>,--dry-run}"
  ```

- The image is pinned to a digest, which is the multi-architecture index of the tag. To update it, look up the digest of the new tag in the registry and replace the tag in [values-transip.yaml](values-transip.yaml), as `<tag>@sha256:<digest>`.
- The records, including the TXT ownership records, have to exist in the TransIP zone for ExternalDNS to keep owning them. When you move the zone, import them with it. Records of sources are created again on the next sync, but records that were created by hand have to be copied.
