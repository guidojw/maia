# Ansible

Ansible playbook for machines setup.

# Install collections

Change directory:

```sh
cd ansible
```

Install collections with:

```sh
ansible-galaxy install -r collections/requirements.txt
```

# Run playbook

The machines have their own playbooks, `site.yml` sets up the `maia` VM (network, K3s, the optional NVIDIA GPU and the cluster settings). The Proxmox host `pleiades` has its own, see [Proxmox GPU passthrough](#proxmox-gpu-passthrough-optional) and [HBA temperature](#hba-temperature). The Raspberry Pi `hyades` has `hyades.yml`, see [Proxmox on a Raspberry Pi](#proxmox-on-a-raspberry-pi-pxvirt). The backup VM `ambrosia` on it has `ambrosia.yml`, see [Proxmox Backup Server](#proxmox-backup-server-ambrosia). The Podman host `polyxo` has `polyxo.yml`, see [Podman host](#podman-host-polyxo). The offsite Raspberry Pi `zeus` has `zeus.yml`, see [Podman on a Raspberry Pi (zeus)](#podman-on-a-raspberry-pi-zeus).

Run the playbook with:

```sh
ansible-playbook -K site.yml
```

# Proxmox GPU passthrough (optional)

The `proxmox_gpu_passthrough` role of `pleiades.yml` prepares the Proxmox host to pass an NVIDIA GPU through to a VM, which the [NVIDIA GPU](#nvidia-gpu-optional) step below needs. It is not part of `site.yml`, as it needs a reboot of the host, which stops the cluster VM, and `site.yml` should not need access to the host.

Add the host to `inventory/my_cluster/hosts.ini`:

```ini
[pleiades]
<proxmox host> ansible_user=root
```

1. **BIOS:** enable VT-d (Intel) or AMD-Vi, this is not automated.
2. **GPU:** on the Proxmox host get the IDs of all functions of the GPU (the GPU and its audio device):

   ```sh
   lspci -nn | grep -i nvidia
   ```

3. **Variables:** set the IDs in `inventory/my_cluster/group_vars/pleiades/main.yml`:

   ```yaml
   proxmox_gpu_pci_ids:
     - "10de:xxxx"
     - "10de:yyyy"
   ```

4. **Run:** `ansible-playbook -k pleiades.yml`. The role enables the IOMMU on the kernel command line (`intel_iommu=on` on Intel and `iommu=pt`, GRUB or systemd-boot), loads the VFIO modules, binds the GPU to `vfio-pci` and blacklists the GPU drivers on the host (`proxmox_gpu_blacklist`, by default the NVIDIA ones).
5. **Reboot:** reboot the Proxmox host yourself, the role does not do it as it stops all VMs, including the cluster. Then check that `lspci -nnk` lists `Kernel driver in use: vfio-pci` for the GPU.
6. **VM:** adding the GPU to the VM is not automated. Give the VM the `q35` machine type, turn memory ballooning off, and add the GPU under `Hardware > Add > PCI Device` with `All Functions` and `PCI-Express` ticked. A VM that is already running only gets the GPU after a full stop and start. The tested VM uses SeaBIOS (the default, OVMF is not needed) and an emulated display (`vga: std`). With `vga: serial0`, which cloud-init images often use, the VM did not boot with the GPU attached (the cause has not been established), so keep the emulated display.

For an NVIDIA GPU, set `nvidia_gpu: true` after this and run `site.yml` again.

The host can no longer use the GPU, nor any other GPU the blacklisted drivers support, which are all NVIDIA GPUs by default (`proxmox_gpu_blacklist`). If the GPU is also the primary graphics of the host, set `proxmox_gpu_disable_framebuffer: true`, which adds `video=vesafb:off,efifb:off` to the kernel command line, as the boot framebuffer of the host otherwise keeps hold of the device, and the host then loses the console of that GPU. The GRUB edit expects `GRUB_CMDLINE_LINUX_DEFAULT` in double quotes, as Proxmox ships it. A VM with a passed through GPU cannot be live migrated or snapshotted with its memory.

## Shared IOMMU group (optional)

Proxmox binds every device in the IOMMU group of a passed through device to `vfio-pci` when the VM starts, so a device that shares the group with the GPU, for example a NIC the host needs, is taken from the host. Check the groups with `find /sys/kernel/iommu_groups -type l`. Moving the card to a slot on another PCIe root port is the safest fix. If that is not possible, set `proxmox_gpu_acs_override: true` in `inventory/my_cluster/group_vars/pleiades/main.yml` and run `pleiades.yml` and reboot, which adds `pcie_acs_override=downstream,multifunction` to the kernel command line and splits the groups in software. The IOMMU then no longer guarantees that the devices that were grouped are isolated from each other, so a VM with the GPU could reach the memory of those devices. On the tested host (Proxmox kernel `7.0.2-6-pve`) the option worked, the GPU ended up alone in its IOMMU group.

## Blocked GPU DMA (optional)

If the driver in the VM fails to initialise the GPU (`NVRM: ... RmInitAdapter failed`) and the host log shows `DMAR: [DMA Read NO_PASID] Request device [<GPU>] ... non-zero reserved fields in PTE` (`dmesg | grep DMAR`), the IOMMU of the host blocks the DMA of the GPU. On the tested host (Proxmox kernel `7.0.2-6-pve`, Intel VT-d) the GPU initialised after turning off the transparent huge pages, whether this fully resolves the faults still has to be verified. Set `proxmox_gpu_disable_thp: true` in `inventory/my_cluster/group_vars/pleiades/main.yml`, run `pleiades.yml` and reboot, which adds `transparent_hugepage=never` to the kernel command line. Until the reboot, `echo never > /sys/kernel/mm/transparent_hugepage/enabled` on the host sets it at runtime, followed by a full stop and start of the VM. The cause has not been established and the setting was only tried on one host. It applies to all processes on the host, which then use 4 KiB pages only, with somewhat more TLB misses and so a small performance cost, and the memory used stays the same.

# NVIDIA GPU (optional)

Set `nvidia_gpu: true` in `inventory/my_cluster/group_vars/all/main.yml` to install the NVIDIA driver and the NVIDIA Container Toolkit for the hardware transcoding of the [media](../media/README.md#hardware-transcoding-nvidia-optional) chart. The `nvidia` role runs after K3s is installed and restarts K3s when the toolkit is installed, as K3s only adds the `nvidia` runtime when it starts. The Kubernetes API is unavailable for a moment during the restart.

Pass the GPU through to the node first, for a Proxmox VM see [Proxmox GPU passthrough](#proxmox-gpu-passthrough-optional), the kernel module loads when the GPU shows up. Then check on the node that `nvidia-smi` lists the GPU.

The role also installs and enables the NVIDIA persistence daemon (`nvidia-persistenced`), which keeps the driver initialised while no process uses the GPU. Without it the driver releases the GPU when the last process closes it and sets it up again on the next use, which can leave the card in a higher power state when idle. Check it on the node with `systemctl status nvidia-persistenced` and `nvidia-smi --query-gpu=persistence_mode,pstate,power.draw --format=csv`, which should show `Enabled` and a low power state (`P8`) with a low draw when no transcode runs.

The driver is the one of Debian (`nvidia-kernel-dkms`, built for the running kernel with the matching headers), so it has to support the GPU. It built and loaded on the Debian cloud kernel (`6.1.0-56-cloud`, Debian 12, driver `535.309.01`) of the tested node. If it doesn't build or load on yours, use the standard kernel instead (`linux-image-amd64`), which the playbooks don't install.

# HBA temperature

The `lm_sensors` role of `pleiades.yml` installs `lm-sensors` on the Proxmox host. From Linux 7.3 the `mpt3sas` driver of an LSI/Broadcom SAS HBA exposes the chip temperature as an hwmon sensor, so `sensors` lists it without a Broadcom tool:

```sh
sensors mpt3sas-pci-*
```

The host kernel has to be 7.3 or newer, the default Proxmox kernel is older and does not have it, so `sensors` shows no HBA until the kernel is upgraded. Set `proxmox_newer_kernel: true` in `inventory/my_cluster/group_vars/pleiades/main.yml` and run `ansible-playbook -K pleiades.yml` to install `proxmox-kernel-7.3` (`proxmox_kernel_package`) from the Proxmox repository. It is in `pve-no-subscription`, which has to be enabled, and is not the default kernel of Proxmox VE 9.2. It is installed next to the current kernel, which stays. The newest installed kernel is the default boot entry, so the host uses it at its next reboot. The role does not reboot, as that stops the VMs.

To try it once, run `proxmox-boot-tool kernel list`, then `proxmox-boot-tool kernel pin <version> --next-boot` with the new version and reboot, so a kernel that does not boot is replaced by the old one at the next power cycle (the option is from memory, check `proxmox-boot-tool help`). A kernel that does not boot or bring up the network needs a monitor and keyboard at the host to pick the old one. Check the running kernel with `uname -r`, `zpool status`, the GPU passthrough and the sensor with `grep -l mpt3sas /sys/class/hwmon/*/name`. To keep the new kernel, `proxmox-boot-tool kernel pin <version>`, to go back `proxmox-boot-tool kernel unpin` after pinning the old version. The driver only registers the sensor when the card reports a temperature. The LSI HBA of this setup does, `sensors` lists its `IOC` (chip) temperature and no board temperature.

# Proxmox on a Raspberry Pi (PXVIRT)

The `hyades.yml` playbook turns a Raspberry Pi 5 with Debian 13 (trixie) on an NVMe drive into a Proxmox host with PXVIRT. Official Proxmox VE 9.2 has an arm64 build, but explicitly does not support the Raspberry Pi, see the [Proxmox roadmap](https://pve.proxmox.com/wiki/Roadmap). PXVIRT is the community fork for arm64 that lists the Pi 5 as supported ([docs](https://docs.pxvirt.lierfang.com/en/README.html)). It is based on Proxmox VE 9.0, so it lags the official release, and it is community software. The install page of PXVIRT only covers Debian 12, the steps for trixie follow it by analogy and are not documented by PXVIRT.

The whole install is reproducible from this repository, in two layers. The first boot of the OS is configured by a cloud-init seed that `hyades-seed.yml` writes to the freshly flashed disk (host name, timezone, keyboard layout, the user with its SSH key and temporary password, SSH on with password login off, optional MOTD and root password). Everything after that is `hyades.yml`. The disk can be flashed again at any time and rebuilt with the steps below. What stays manual is flashing the disk and mounting its boot partition. Secrets (the temporary passwords) come from `inventory/my_cluster`, which is not in git.

Add the Pi to `inventory/my_cluster/hosts.ini`:

```ini
[hyades]
<raspberry pi>
```

Copy the variables of `inventory/sample/group_vars/hyades/main.yml` to `inventory/my_cluster/group_vars/hyades/main.yml` and set them. `rpi_seed_hostname`, `rpi_seed_user` and `rpi_seed_ssh_public_keys` are for the seed. `rpi_seed_initial_password` is required, as sudo asks for the password (see below) and the seed refuses to render without it. It is a temporary password in plain text: it ends up in `user-data` on the boot partition and cloud-init keeps a copy on the disk, so change it with `passwd` after the first login. `rpi_seed_root_initial_password` is required too: a temporary plain-text password for root, which is the login of the Proxmox web UI, that you change with `passwd` after the first login in the same way. The timezone (`rpi_seed_timezone`) and the Wi-Fi country (`rpi_seed_wifi_country`, two capital letters) have their values in [rpi_cloud_init_seed/defaults/main.yml](roles/rpi_cloud_init_seed/defaults/main.yml). The user is created with cloud-init's `user:` form, so it gets the groups of the default user in `cloud.cfg`, including an `lpadmin` group that cloud-init creates as the image does not have it. The seed sets `sudo: ALL=(ALL) ALL`, so sudo asks for the password. Run the Ansible steps with `-K` and the password you changed to after the first login. The seed sets the keyboard layout to `us`. `rpi_seed_motd` is the text of `/etc/motd`. `pxvirt_address` has to be the address the Pi has now, with its prefix length, as the network step makes it static and a different address leaves Ansible without a connection after the reboot. Give the Pi a fixed address on the router too, outside the DHCP pool, as Proxmox does not work with a changing address. `pxvirt_domain` is the domain of the host name, for example `pve` for `hyades.pve`.

## Install the OS

1. **Flash:** write Raspberry Pi OS Lite (64-bit, Debian 13 trixie) to the NVMe drive with Raspberry Pi Imager, for example through a USB adapter. Skip the OS customisation of Imager, the seed replaces it. Imager ejects the disk when it has finished, so unplug the adapter and plug it in again before the next step.
2. **Seed:** mount the boot partition of the disk (the small FAT one, it holds `cmdline.txt`) and run `ansible-playbook hyades-seed.yml -e rpi_seed_dir=<mount point>`. It writes `user-data`, sets `dtparam=pciex1_gen=3` in `config.txt` so the NVMe drive runs at PCIe Gen 3 from the first boot (the SSH-based steps below only run once the Pi has booted, so it cannot wait for them), adds the Wi-Fi country `rpi_seed_wifi_country` to `cmdline.txt` as `cfg80211.ieee80211_regdom=` (the image prints a warning about blocked Wi-Fi at every login without it), and refuses a directory without `cmdline.txt`, so it does not write to the wrong disk. Raspberry Pi OS Lite reads the seed from this partition on its first boot, as the `NoCloud` datasource of the image is set to `file:///boot/firmware`. The seed only configures the first boot, cloud-init runs it once per disk.
   In WSL the boot partition is a Windows drive with the label `bootfs`. After you plug the disk in again, Explorer shows it with a drive letter, for example `E:`. WSL does not mount a drive that appears after it started, so mount it by hand, with the letter Windows shows, and check that it lists `cmdline.txt` and `config.txt`:

   ```sh
   sudo mkdir -p /mnt/e
   sudo mount -t drvfs E: /mnt/e -o uid=$(id -u),gid=$(id -g)
   ls /mnt/e
   ```

   Then run the seed with `-e rpi_seed_dir=/mnt/e`. The `uid` and `gid` options make your user the owner of the files on the drive, without them Ansible cannot write there and fails with `Operation not permitted`. The play runs locally, so it needs no SSH. When it has finished, run `sudo umount /mnt/e` and eject the drive from Windows before you remove it.
3. **Boot:** unmount the partition, put the disk in the Pi and start it with the network cable plugged in. Try to log in over SSH with your key after a few minutes, at the address the router gave the Pi. SSH only answers once cloud-init has finished the first boot, so if it does not answer yet, wait a little and try again. If it still does not answer, connect a monitor and keyboard to the Pi to see what went wrong. Once you are in, `cloud-init status --long` shows that it finished, and `/var/log/cloud-init.log` shows the errors if it reports any. Change the temporary password with `passwd` (and the one of root with `sudo passwd root`, if you set one).

## Install Proxmox

Run `ansible-playbook -K hyades.yml` to run the three steps in order. The Pi reboots after each step that changed something, and the play waits until it answers over SSH again (ten minutes at most, then the play fails). `ansible_ssh_common_args` in the group variables of `hyades` sets SSH keep-alives, so a connection that drops during a long task fails after about two minutes instead of hanging. The steps are safe to run again, and if the install was cut off, run `sudo dpkg --configure -a` on the Pi first. To run a single step, add its tag, for example `--tags boot`. The steps:

1. **Boot settings** (tag `boot`): The default kernel of the Pi 5 uses 16 KiB memory pages, and the PXVIRT docs say to use the 4 KiB kernel. The role sets `kernel=kernel8.img` in `config.txt`, sets `usb_max_current_enable=1` to raise the current limit of the USB ports (a USB SSD on a 3 A supply stalled and disconnected under writes with the default limit, so check that the supply can carry it, `vcgencmd get_throttled` has to stay `0x0` under load), and adds the cgroup memory parameters to `cmdline.txt`, after checking `kernel8.img` and `initramfs8` exist. After the reboot, check `getconf PAGESIZE` prints `4096`, `uname -r` ends in `rpi-v8`, `ls /dev/kvm` exists and `grep memory /sys/fs/cgroup/cgroup.controllers` prints `memory` (the system uses cgroup v2, where `/proc/cgroups` does not list it). The memory controller is reported to be forced off on the Pi 5 ([pxvirt#213](https://github.com/jiangcuo/pxvirt/issues/213)), if it is missing LXC containers lack memory statistics. If the Pi does not boot, remove the `kernel=` line from `config.txt` on the firmware partition (for example with the NVMe in another machine), or copy `config.txt.orig` over it, the role keeps the original `config.txt` and `cmdline.txt` next to them as `.orig` files.
2. **Network** (tag `network`): Proxmox needs `ifupdown2` and a bridge, so the role installs the PXVIRT build of `ifupdown2` (the web UI refuses to change the network with the build of Debian, so the repository is added first, see the install step), writes `/etc/network/interfaces` with the VLAN aware bridge `vmbr0` on `eth0` that holds the address, so VMs and containers can be on the LAN, sets `/etc/resolv.conf` and `/etc/hosts` and disables NetworkManager, without stopping it, so the SSH connection of the run stays up. The host switches at the reboot, and a wrong setting locks you out of SSH, so check the address, gateway and DNS in your `group_vars` before you run it. The play then fails after waiting for the Pi, and getting back in needs a console on the Pi or a reflash of the disk. Whether installing `ifupdown2` while NetworkManager runs is safe has not been verified. After the reboot, check `ip -br addr`, `ip route` and `hostname --ip-address` (it must print the address, not `127.0.1.1`).
3. **Install** (tag `install`): The role refuses to run when the kernel is not the 4 KiB one, NetworkManager still runs or the host name resolves to the loopback. The `pxvirt_repository` role, which the network and the install step both run first, adds the PXVIRT repository, limited to arm64 as a repository without that has been reported to fail ([pxvirt#202](https://github.com/jiangcuo/pxvirt/issues/202)). It writes the repository to `/etc/apt/sources.list.d/pxvirt-sources.list`, the file that `pve-manager` ships with the bookworm suite, so the Pi has the repository only once and with the right suite. The install keeps this file, as the apt module keeps changed configuration files. The role then simulates the install first. It stops when the simulation removes the kernel or the boot packages, or installs a Proxmox kernel, as it is not known whether `proxmox-ve` brings a kernel on the Pi. It then installs Proxmox VE. The signing key of the repository is downloaded without a fingerprint check, so compare it with the one in the PXVIRT docs.

Then open `https://<address>:8006` and log in with the realm `Linux PAM` as `root`, with the password from `rpi_seed_root_initial_password`. The network step owns `/etc/network/interfaces`, so network changes belong in [interfaces.j2](roles/pxvirt_network/templates/interfaces.j2): a rerun of the network step writes the file again and a change made in the web UI is lost, and a rerun only reboots when the file differs. Run it with `--check --diff` first to see the change.

Arm64 VMs need UEFI (OVMF) with an EFI disk, SCSI or NVMe disks, CPU type `host`, and an aarch64 ISO, see the [PXVIRT guest docs](https://docs.pxvirt.lierfang.com/en/setup/Linux-on-port.html). Everything is on the root filesystem of the NVMe drive, the default `local` storage is `/var/lib/vz`, so use qcow2 for snapshots.

# Proxmox Backup Server (ambrosia)

The `ambrosia.yml` playbook installs Proxmox Backup Server in a Debian 13 (trixie) arm64 VM on `hyades`. Proxmox does not publish an arm64 build, the PXVIRT repository does not have the server either, but the Lierfang repository `https://mirrors.lierfang.com/pxcloud/pbs` does (4.0.6-2 and 4.2.0-1 at the time of writing). The role installs 4.0.6-2 (`pbs_version`, empty installs the newest) as 4.2.0-1 does not install: it needs `proxmox-termproxy` 2.0.3 and `proxmox-widget-toolkit` 5.1.1, the repository has 2.0.2 and 5.0.5. The `hyades` host has `proxmox-backup-client` 4.0.6-2 from the PXVIRT repository, the same version. A PXVIRT build has been reported to fail incremental backups to a Proxmox Backup Server ([pxvirt#198](https://github.com/jiangcuo/pxvirt/issues/198)), so back up a throwaway VM twice and restore it before relying on it. A server on the host it backs up does not protect against that host failing, so keep a second copy of VM 200 somewhere else.

Create the VM yourself, the playbook does not. It needs:

- **Image:** the Debian 13 arm64 cloud image (`debian-13-generic-arm64.qcow2` from `cloud.debian.org/images/cloud/trixie/latest/`), imported from `/var/lib/vz/import/`, UEFI (OVMF) with an EFI disk, the default machine type and CPU type `host`. Cloud-init needs a drive on SCSI or SATA, as the arm64 machine type has no IDE bus.
- **User:** a user with sudo and your SSH key, for example from a `cicustom` user-data snippet. The cloud image has no login until cloud-init has created it. Leave `hostname:` out of a snippet that several VMs share, as it overrides the name of every VM.
- **Host name:** `cicustom` does not set the host name from the VM name, so the VM stays on `localhost`. Set it with `sudo hostnamectl set-hostname ambrosia` and add `127.0.1.1 ambrosia` to `/etc/hosts`. The role refuses to run while the name is `localhost`.
- **Disks:** a boot disk of 16 GB or more, cloud-init grows the root file system at the next boot, and an empty second disk for the datastore.

Add the VM to `inventory/my_cluster/hosts.ini`:

```ini
[ambrosia]
<ambrosia>
```

Copy the variables of `inventory/sample/group_vars/ambrosia/main.yml` to `inventory/my_cluster/group_vars/ambrosia/main.yml` and set them. `pbs_datastore_name` and `pbs_datastore_disk` go together: the name of the datastore and the name of the empty disk without `/dev/` (see `lsblk`), which the role formats with ext4, mounts under `/mnt/datastore` and adds as the datastore through `proxmox-backup-manager disk fs create`. The role refuses to touch a disk that has a partition or a file system. Leave both empty to create the datastore in the web UI. `pbs_admin_users` lists users, for example `guido@pam`, that get the Admin role, they have to exist on the VM as Linux users. `pbs_version` defaults to 4.0.6-2, which is not in the sample variables, as the role sets it.

Run it with `ansible-playbook -K ambrosia.yml`. The role adds the Lierfang repository, sets postfix, which the server depends on, to local mail only, installs `proxmox-backup-server`, then creates the datastore and the admin users. It is safe to run again. Then open `https://<address>:8007` and log in with the realm `Linux PAM`. Add the server as storage on a Proxmox host with Datacenter, Storage, Add, Proxmox Backup Server, using the fingerprint of the server certificate, which the web UI of the server shows.

# Podman on a Raspberry Pi (zeus)

`zeus.yml` sets up `zeus`, an offsite Raspberry Pi with Raspberry Pi OS that is connected to the router through WireGuard. It runs rootful Podman, and the ports of its containers can only be reached over the tunnel, not from the offsite LAN.

Add the host to `inventory/my_cluster/hosts.ini`, with the address over which Ansible reaches it, and set the variables of the sample `inventory/sample/group_vars/zeus/wireguard.yml` in `inventory/my_cluster/group_vars/zeus/wireguard.yml`:

```ini
[zeus]
<zeus>
```

Run all plays with `ansible-playbook -K zeus.yml`, or one of them with its tag. Add `--check --diff` first to see what would change:

- `wireguard`: the `wireguard` role, the tunnel, see [WireGuard](#wireguard).
- `podman`: the `podman` role and the `podman-wireguard` role, Podman and the firewall.
- `pbs`: the `pbs-podman` role, Proxmox Backup Server in a container, see [Proxmox Backup Server in Podman](#proxmox-backup-server-in-podman).
- `rclone`: the `rclone-podman` role, an SFTP server that clients back up to, see [rclone SFTP server](#rclone-sftp-server).
- `reresolve`: the `wireguard-reresolve` role, a timer that makes WireGuard resolve the endpoint name again.
- `verify`: only runs when asked for, with `ansible-playbook -K zeus.yml --tags verify`. It starts a test container (`podman_wireguard_test_image`, port `podman_wireguard_test_port`) on the tunnel address, fetches it from the machine that runs Ansible, which has to reach the tunnel, tries the LAN address of zeus, and removes the container. The LAN check only means something when the machine that runs Ansible is on the offsite LAN, from anywhere else the address is unreachable anyway. Test it from a host on that LAN as well.

## WireGuard

The `wireguard` role installs `wireguard-tools`, writes `/etc/wireguard/<wireguard_interface>.conf` (`wg0`, mode `0600`) and enables `wg-quick@wg0`. Set `wireguard_address` (with the prefix length), `wireguard_private_key` and `wireguard_peers`, see the sample. Keep the private key and the preshared keys in a vault. The task that writes the file does not log or diff, as that would print the keys. A change of the peers is applied with `wg syncconf`, which does not interrupt the tunnel. A changed address needs `systemctl restart wg-quick@wg0`, which does. `wireguard_dns` needs `resolvconf` (the package `openresolv`), which the role does not install, so it is empty by default. The service of Debian already sets `WG_ENDPOINT_RESOLUTION_RETRIES=infinity`, so `wg-quick` keeps trying to resolve the endpoint name at boot until the network is up.

The role replaces an existing configuration, so copy its keys and peers into the variables first. Compare the result with the old file (`sudo cat /etc/wireguard/wg0.conf` before the first run), as options that the role does not know, such as `PostUp`, are dropped.

## Podman and the firewall

The `podman-wireguard` role:

- **Podman:** uses the [`podman` role](#podman) of polyxo for the installation (`podman`, `netavark`, `aardvark-dns`, `crun` and `catatonit`, without recommended packages) as a dependency, without its socket, forwarding and network, which polyxo needs and zeus does not. Those are the variables `podman_packages`, `podman_install_recommends`, `podman_socket`, `podman_forwarding` and `podman_network_create` of that role. The role itself installs `nftables`.
- **Storage:** checks that `podman_wireguard_storage` (`/var/lib/containers`) is a mount of its own, and that Podman keeps its data there, so the images do not fill the SD card. `podman-restart.service` waits for that mount.
- **Firewall:** the tunnel address is `wireguard_address` without its prefix length (`podman_wireguard_address`), the interface is `wireguard_interface`. `/etc/podman-wireguard.nft` is loaded at boot by `podman-wireguard-firewall.service`, in its own table `podman_wireguard`. It drops traffic that arrives on another interface than the tunnel, loopback or a Podman network and is addressed to the tunnel address (the kernel would otherwise accept it on `eth0`). It also drops new forwarded connections, except from a container to anywhere and from the tunnel to a container, so zeus does not route between the LAN and the tunnel. Podman enables IP forwarding, which is why the second rule is needed.
- **Restart at boot:** enables `podman-restart.service`, which starts the containers with `restart: always`, after the firewall.
- **Memory cgroup:** the Raspberry Pi kernel has the memory controller, but the firmware turns it off, and memory limits of containers need it. The image and the adoption of the running system add `cgroup_enable=memory cgroup_memory=1` to `cmdline.txt` (`zeus_image_cmdline_args`, set it to an empty list to leave it off), which counts after a reboot. This role does not touch `cmdline.txt`, and the PBS and rclone roles stop when a memory limit is set and the controller is off.

Publish a port on the tunnel address, never on all addresses. Rootful Podman does that with nft rules, so only traffic to that address matches:

```sh
sudo podman run --detach --restart=always --publish <address of wg0>:8080:80 <image>
```

or in a compose file: `ports: ["<address of wg0>:8080:80"]`. A port published without an address is open on the LAN of zeus, the firewall only protects the tunnel address. Put big data, such as a datastore or a cache, on `/mnt/hdd1` with a bind mount.

## Proxmox Backup Server in Podman

The `pbs-podman` role runs the server of the [`pbs` role](#proxmox-backup-server-ambrosia) in a container. Lierfang only publishes `.deb` packages, so the role builds an image on zeus (`localhost/pbs:<pbs_podman_version>`, about 420 MB): Debian trixie with systemd, which runs `proxmox-backup` and `proxmox-backup-proxy` as in a VM, and the packages of the same repository and version (`pbs_podman_version`, default `4.0.6-2`). `postfix`, which the server depends on, `getty` and the binfmt mount are masked. The image is rebuilt when the Containerfile, the key or the version changes, which restarts the container.

A Quadlet unit, `/etc/containers/systemd/pbs.container`, runs it as `pbs.service` after the firewall of the `podman-wireguard` role, with the web interface and API on `<tunnel address>:8007` only (`pbs_podman_address`, default the address of `wireguard_address`). The data is under `pbs_podman_data` (`/mnt/hdd1/pbs`, which has to be on a volume of its own): `etc` (configuration and keys), `lib` (state), `log` and `datastore`. Back up `etc`, as it holds the keys. `pbs_podman_datastore_name` creates a datastore in `datastore`, and `pbs_podman_admin_user` with `pbs_podman_admin_password` creates a user of the realm `pbs` (for example `guido@pbs`) with the Admin role. There is no Linux user to log in with, as in the VM. The password is passed on the command line of `podman exec` once, when the user is created. Creating the datastore takes minutes on a hard disk, as the server creates 65536 directories, and the role waits for it. Open `https://<tunnel address>:8007` and add the server on another Proxmox host with its fingerprint.

`pbs_podman_memory` and `pbs_podman_cpus` limit the container. A memory limit needs the memory cgroup, see `zeus_image_cmdline_args`. Without a limit, garbage collection and verification can take most of the 1 GB of RAM of a Raspberry Pi 3 and swap on its SD card. The server was not made for that, so keep its datastore small and test a restore. As for the PXVIRT client, back up a throwaway VM twice and restore it before relying on it, see [Proxmox Backup Server (ambrosia)](#proxmox-backup-server-ambrosia).

## rclone SFTP server

The `rclone-podman` role runs `rclone serve sftp` (`rclone_podman_image`) as a Quadlet unit, `rclone.service`, on `<tunnel address>:2022` only (`rclone_podman_address` and `rclone_podman_port`). Clients on the LAN, which reach the tunnel through the router, back up to it with any SFTP client, such as an rclone remote of type `sftp`:

```sh
rclone sync <source> :sftp:/<path> --sftp-host <tunnel address> --sftp-port 2022 --sftp-user backup --sftp-key-file <private key> --sftp-known-hosts-file <file>
```

Put the public keys of the clients in `rclone_podman_authorized_keys` (the sample has the variable), any user name works with one. There is no password login. The files are in `rclone_podman_data/files` (`/mnt/hdd1/rclone`, on a volume of its own) and the host keys in `rclone_podman_data/cache`, so they survive a restart, pin them on the clients. The container runs as `nobody`, with a read-only file system, no capabilities and `no-new-privileges`. `rclone_podman_memory` and `rclone_podman_cpus` limit it, see the note on the memory cgroup above.

Tested with Docker on emulated arm64 with the same options: the server starts, a key can upload a file and the host key stays the same after a restart. Not tested: Podman and the Quadlet unit.

## Image of zeus and reinstall from offsite

`zeus-image.yml` builds the image of zeus, with the settings it has now, and the script `zeus-reimage` installs it on the running Pi from a distance. The image is the official Raspberry Pi OS Lite (64-bit, trixie) image, `zeus_image_url` with its pinned `zeus_image_sha256` (2026-12-22, the one zeus runs), enriched in the same way as [Proxmox on a Raspberry Pi](#proxmox-on-a-raspberry-pi-pxvirt): the `zeus_image` role unpacks it, writes a cloud-init seed to its boot partition with the `rpi_cloud_init_seed` role and compresses it again. Nothing else in the image changes, the settings are applied by cloud-init at the first boot:

- **Seed:** host name, time zone, keyboard layout `gb` (`rpi_seed_keyboard_layout`), the user with its SSH keys and password hash, SSH on with password login off (and `/etc/ssh/sshd_config.d/10-zeus.conf`, `zeus_image_write_files`), `wireguard-tools` (`zeus_image_packages`) and the file systems of the data disk in `/etc/fstab`, by label (`containers` on `/var/lib/containers` and `hdd1` on `/mnt/hdd1`, with `nofail`, `zeus_image_mounts`).
- **`config.txt` and `cmdline.txt`:** `dtoverlay=disable-wifi` (`zeus_image_config_lines`), after checking that the last section is `[all]`, the memory cgroup arguments (`zeus_image_cmdline_args`) and the Wi-Fi country from the seed role.
- **Not in the image:** the WireGuard tunnel, unless `zeus_image_wireguard: true` writes the configuration of the `wireguard` role to `/etc/wireguard/wg0.conf` (then `user-data` on the boot partition, and so the image, holds the private key, keep it secret); the Podman, firewall, PBS and rclone setup, which `zeus.yml` does after the boot; the partitions of the data disk, which the image assumes exist with those labels.

Set the variables of the sample `inventory/sample/group_vars/zeus/image.yml` in `inventory/my_cluster/group_vars/zeus/`: `rpi_seed_user`, `rpi_seed_ssh_public_keys` and `rpi_seed_initial_password_hash`, with the hash made by `mkpasswd --method=sha-512` and kept in a vault. The seed role has new optional settings for this, `rpi_seed_initial_password_hash`, `rpi_seed_require_root_password`, `rpi_seed_pcie_gen3`, `rpi_seed_keyboard_layout`, `rpi_seed_config_lines`, `rpi_seed_packages`, `rpi_seed_mounts`, `rpi_seed_write_files` and `rpi_seed_runcmd`. The defaults keep the behaviour of `hyades-seed.yml`. Build the image on a Linux machine with `xz` (Windows needs WSL), with `ansible-playbook -K zeus-image.yml`. It needs root for the loop device and the mount of the boot partition of the image, and writes `zeus.img.xz`, `zeus.img.xz.sha256` and `zeus-reimage` to `zeus_image_dir` (`~/zeus-image`). The role tests the archive after writing it. To flash a Pi on the spot instead, write `zeus.img.xz` to the SD card with Raspberry Pi Imager or `xzcat | dd`. Without `zeus_image_wireguard` that Pi has no tunnel, so it can only be reached from its own LAN.

### Install it from offsite

This replaces the system on the SD card of a running zeus, which sits at another location and is reached through the tunnel. It cannot overwrite the SD card while it runs from it, so `zeus-reimage` first writes the new system to a temporary partition at the end of the data disk (the staging system), boots that, and then writes the SD card from it. The SSH host keys, `/etc/wireguard` and `/etc/machine-id` of the running system are copied at each step, so the Pi stays the same machine and comes back on the tunnel by itself. It needs `STAGE_SIZE` (`8GiB`) of unallocated space at the end of the data disk and the room for the image (about 3 GiB) on the data disk. Check this with `lsblk` and `sudo sfdisk --list-free /dev/sda`. The data disk keeps its data, the script only adds and later removes a partition at its end.

1. **Copy:** from the machine with the image, over the tunnel:
   ```sh
   ssh <zeus> 'sudo install -d -o <user> /mnt/hdd1/reimage'
   scp ~/zeus-image/zeus.img.xz ~/zeus-image/zeus.img.xz.sha256 ~/zeus-image/zeus-reimage <zeus>:/mnt/hdd1/reimage/
   ```
2. **Stage:** `sudo /mnt/hdd1/reimage/zeus-reimage stage`. It checks the checksum, and that the image makes cloud-init wait for the mount of the boot partition (otherwise it stops), unpacks the image, adds the partition (label `zeus-stage`), writes the root file system to it, copies the identity and the boot files (to `/boot/firmware/zeus-stage`), and installs a guard in the staging system. It changes nothing about the boot yet. Check the output and `lsblk`.
3. **Switch:** `sudo /mnt/hdd1/reimage/zeus-reimage switch`. It refuses a seed that has no `user` or that `cloud-init schema` rejects (the check is skipped with a warning when cloud-init is not installed on the running system). It keeps copies of `config.txt` and the seed files (`*.zeus-orig`), puts the new seed in the root of the boot partition, where cloud-init reads it, and appends `os_prefix=zeus-stage/` to `config.txt`. Then `sudo reboot`.
4. **Check the staging system:** after about 5 to 10 minutes (the first boot installs `wireguard-tools` over the LAN of zeus), the tunnel is up and you can log in: `findmnt -no LABEL /` says `zeus-stage` and `cloud-init status` says `done`. If there is no handshake within 20 minutes of the boot, the guard (`/usr/local/sbin/zeus-boot-guard`, only active on the staging system) restores the old `config.txt` and the old seed files and reboots into the old system, so you are back where you started. The reason is in the journal of the staging system (`journalctl -t zeus-boot-guard`, `/var/log/cloud-init.log`), which you can read by mounting the partition with the label `zeus-stage`.
5. **Final:** `sudo /mnt/hdd1/reimage/zeus-reimage final`. It refuses to run when `cloud-init status` on the staging system is not `done` (`FORCE=yes` overrides), asks for `YES`, writes the boot and root partitions of the image to the SD card, grows the root file system, replaces the `PARTUUID`s with `UUID`s in `fstab` and `cmdline.txt` (`resize` is dropped, the file system is grown already) and copies the identity again. **This is the step without a fallback**: the SD card holds nothing bootable until it has finished, and a failed write means a trip to the site with another SD card. Do not interrupt it. Then `sudo reboot`.
6. **Check the new system:** `findmnt -no SOURCE /` is `/dev/mmcblk0p2`, `cloud-init status` says `done`, and `zeus.yml` runs again.
7. **Clean up:** `sudo /mnt/hdd1/reimage/zeus-reimage cleanup` wipes and deletes the staging partition, as it holds copies of the host keys and the tunnel configuration, and removes `/mnt/hdd1/reimage`. The old system may remain in unused blocks of the SD card. To remove it, fill the free space and delete the file: `sudo dd if=/dev/zero of=/zero.fill bs=4M; sudo rm /zero.fill; sudo fstrim -av`, and the same for `/boot/firmware/zero.fill`.
8. **Run `ansible-playbook -K zeus.yml`** to put Podman, the firewall and the rest back.

If step 3 to 5 stalls, the old system is still on the SD card until `final` starts. To go back by hand, remove the `os_prefix` line from `config.txt` on the SD card, or put `config.txt.zeus-orig` back.

### Which step for which change

cloud-init applies the seed once per instance, the `instance_id` in `meta-data` (`rpios-image` in the image), and not again at the next boots.

- **A change to the running zeus** (a package, a setting, a role) goes in `zeus.yml`, with the roles that exist, and is run on the system itself. Changing the seed does not change the running system.
- **A change that a new system must have** goes in the seed (`zeus_image_*` and `rpi_seed_*` variables), the image is built again and installed with the steps above. That replaces the whole system on the SD card, it is for a new OS release, a broken SD card or a rebuild, not for routine changes.
- **Both**, for the baseline that only the seed sets now (the SSH drop-in, the file systems in `fstab`, `disable-wifi`, host name and keyboard): change the variables for the next image build, and apply the change to the running system by hand. There is no Ansible role for this baseline yet, so the two can differ without anyone noticing. A role that sets the same variables on a running system would fix that.

### Keeping cloud-init working through the switch

- The staging system is a fresh copy of the image root, with cloud-init on and no state, so it applies the seed whatever the running system does, and it reads the seed from the boot partition of the SD card, which `switch` overwrites. The old files are kept as `*.zeus-orig`, and the guard puts them back.
- `os_prefix` only moves what the firmware loads (kernel, device tree, `cmdline.txt`). cloud-init reads `/boot/firmware` after the OS has mounted it, which `fstab` of the staging system does by `UUID` (`stage` sets it to the SD card, as the image has a `PARTUUID` that is not that of the card).
- The mount ordering is in the image: `41-rpi-firmware-mount.conf` gives `cloud-init-main.service` `RequiresMountsFor=/boot/firmware`, see above. Check it on the system that you built from with `systemctl show cloud-init-main.service -p RequiresMountsFor`, it has to list `/boot/firmware`. A newer image release could change this, so look again when `zeus_image_url` changes.
- After the staging boot, `cloud-init status --long` has to say `done` before `final`. If it does not, the new system on the SD card would configure itself in the same way, so stop and read `/var/log/cloud-init.log`.

## Re-resolve the endpoint

`wg-quick` resolves the endpoint name once, when the tunnel comes up. The `wireguard-reresolve` role installs `wg-reresolve.timer`, which runs every `wireguard_reresolve_interval` (`30s`). When the latest handshake of `wireguard_reresolve_interface` (`wg0`) is older than 135 seconds, it resolves the endpoint name of each peer again and sets it with `wg set`, which does not interrupt the tunnel. Run `DRY=1 /usr/local/sbin/wg-reresolve` to see what it would do.

# Podman host (polyxo)

`polyxo.yml` sets up `polyxo`, a Debian host that runs rootful Podman. It runs its own Traefik, shares a floating address with maia ([Floating address](#floating-address-keepalived)), and maia's Traefik reads the routes of its containers through a tunnel, see [Routes from maia to polyxo](#routes-from-maia-to-polyxo-traefik-kop) and the [Traefik README](../traefik/README.md#podman-provider).

Add the host to `inventory/my_cluster/hosts.ini`:

```ini
[polyxo]
<polyxo>

[keepalived_vip:children]
maia
polyxo
```

Run all plays with `ansible-playbook -K polyxo.yml`, or one of them with its tag:

- `keepalived`: the floating address, see [Floating address](#floating-address-keepalived).
- `podman`: Podman and what the containers need, see [Podman](#podman).
- `traefik`: the `traefik-podman` role, polyxo's own Traefik in Podman.
- `traefik-kop`: the `traefik-kop` role, which publishes the routes of the containers to maia, see [Routes from maia to polyxo](#routes-from-maia-to-polyxo-traefik-kop).
- `whoami`: the `whoami-podman` role, a test app, see [Test app](#test-app-whoami).
- `pihole`: the `pihole-podman` role, the secondary Pi-hole, see [Secondary Pi-hole](#secondary-pi-hole-pihole).

## Podman

The `podman` role installs `podman`, `podman-compose` and `socat` (`podman_packages`), and runs everything as root. A rootful network is a real host interface, so the containers get addresses that other hosts can route to. A rootless one lives in a user namespace and cannot be reached from outside the host. The role:

- **Socket:** (`podman_socket`) enables the root `podman.socket`. A `podman` group, with the SSH user as a member, owns the socket through a drop-in (`SocketGroup=podman`), so a member of the group can open it. The package creates `/run/podman` as `0700` at every boot, so the role overrides that with `/etc/tmpfiles.d/podman.conf` (`0750`, group `podman`).
- **Network:** (`podman_network_create`) creates the dual-stack bridge `podman1` (`podman_network_ipv4_subnet`, `podman_network_ipv6_subnet`).
- **Forwarding:** (`podman_forwarding`) enables IPv4 and IPv6 forwarding in `/etc/sysctl.d/90-podman-forwarding.conf`. IPv6 forwarding stops the kernel from accepting router advertisements, so `accept_ra` is set to `2` on `eth0`.
- **Restart at boot:** enables `podman-restart.service`, which starts the containers with `restart: always`. The compose files use that policy, `unless-stopped` is not started at boot by that service.

The socket is root-equivalent: whoever can use it can start a privileged container. Only the `podman` group and the containers that mount it (`traefik-podman` and `traefik-kop`) can reach it.

## Routes on maia

Maia reaches the containers through static routes to the networks of `podman1` via polyxo. Set `network_routes` in `inventory/my_cluster/group_vars/maia/network.yml`:

```yaml
network_routes:
  - to: 10.89.0.0/16
    via: <polyxo IPv4 address>
  - to: fd00:2::/64
    via: <polyxo IPv6 address>
```

The network role writes them to `/etc/netplan/70-routes.yaml`, on the parent interface. The gateways are the global addresses of polyxo (`ip -6 addr show scope global` lists the IPv6 one), not the addresses of `podman1`. Apply them with `ansible-playbook -K maia.yml --tags network`, then check with `ip route get 10.89.0.1`, which has to say `dev eth0`. The gateway has to be on-link on the interface, otherwise the kernel rejects the route while `netplan apply` still succeeds, and systemd-networkd then marks the link failed. Polyxo itself needs no routes to maia, as Cilium masquerades the traffic of the pods to the address of the node.

## Tunnel key

The `ssh-tunnel` role of `maia.yml` generates a key pair on maia and authorises the public key for `ssh_tunnel_remote_user` on `ssh_tunnel_remote_host` (set in `inventory/my_cluster/group_vars/maia/ssh-tunnel.yml`). The key is restricted to `restrict,command="socat stdio <target>"`, with the target in `ssh_tunnel_remote_target` (`TCP:127.0.0.1:6379`, the Redis of [traefik-kop](#routes-from-maia-to-polyxo-traefik-kop)). It has no shell and cannot forward ports, and it reaches only that Redis, which is read with a password.

```sh
ansible-playbook -K maia.yml --tags ssh-tunnel
```

The role also fetches the private key with the generic `fetch_ssh_key` role, to `ssh_tunnel_key_dest` (`~/.ssh/traefik_podman_id_ed25519`) on the machine that runs Ansible, with mode `0600`. To fetch it again without the other steps, use `--tags ssh-tunnel-key`. Pass it to Helm with `--set-file`, see the [Traefik README](../traefik/README.md#podman-provider). The role fails when the key cannot be authorised on the remote host, so an unreachable host or an empty `ssh_tunnel_remote_host` or `ssh_tunnel_remote_user` stops it.

## Routes from maia to polyxo (traefik-kop)

[traefik-kop](https://github.com/jittering/traefik-kop) reads the labels of the containers on polyxo and publishes the routes to a Redis on polyxo. Maia's Traefik reads that Redis with its Redis provider, through the SSH tunnel of [Tunnel key](#tunnel-key), so no port is open on the LAN and maia has no access to the Podman API. The `traefik-kop` role runs both (`ansible-playbook -K polyxo.yml --tags traefik-kop`). Its variables, in `inventory/my_cluster/group_vars/polyxo/traefik-kop.yml` (see the [sample](inventory/sample/group_vars/polyxo/traefik-kop.yml)):

- `traefik_kop_redis_password`: required, at least 16 characters of letters, digits, `.`, `-` and `_`. Keep it in a vault, and pass the same to the traefik chart as `global.podman.redisPassword`. It is written to `/opt/traefik-kop/redis.conf` (owner 999, mode `0400`) and `traefik-kop.env` (root, `0600`).
- `traefik_kop_bind_ip` (default the address of polyxo): the address that the published services point to, so the address that maia reaches polyxo on.
- `traefik_kop_prefix` (default `kop.maia`): only labels that start with it are published. The plain `traefik.*` labels are for polyxo's own Traefik, and traefik-kop ignores them.

A container has two sets of labels, one for polyxo's Traefik and one, with the prefix, for maia:

- **Plain HTTP, served by maia**: the `kop.maia.traefik.http.*` labels with the `web` entrypoint and `kop.maia.traefik.docker.network=podman1`, so that maia sends the request to the address of the container on `podman1`, see [Routes on maia](#routes-on-maia). See the [whoami template](roles/whoami-podman/templates/docker-compose.yml.j2).
- **HTTPS, terminated by polyxo**: the plain labels give polyxo's Traefik the router and the certificate. The `kop.maia.traefik.tcp.*` labels give maia a router with `HostSNI(...)`, `tls.passthrough=true` and a service on port `443`, which traefik-kop points to `traefik_kop_bind_ip`, so maia passes the connection through to polyxo's Traefik. Do not set `traefik.docker.network` in these labels, as traefik-kop would then use the address of the container and not that of polyxo. See the [Pi-hole template](roles/pihole-podman/templates/docker-compose.yml.j2). The passthrough keeps working when maia is down, as polyxo then answers on the floating address with its own certificate.
- **Port of a published container:** when the container publishes the port that the label names, traefik-kop replaces it with the published host port. That is why the Pi-hole only has the passthrough labels in macvlan mode, where it publishes nothing. Without macvlan, list its host in `global.podman.hosts` of the traefik chart instead.

ExternalDNS cannot read these routes, as they are not Kubernetes objects. Create the DNS records of the hosts with `global.podman.hosts` of the [external-dns chart](../external-dns/README.md) or a wildcard record. The hosts in `global.podman.hosts` of the traefik chart stay for what is no container, such as the Home Assistant VM.

## Apps on polyxo

The apps on polyxo (`traefik-podman`, `whoami-podman`) share the generic role `podman_app`. It creates the home directory of the app, the directories and empty files the app needs, renders the compose template, runs `podman-compose up -d` as root, and fails when the container does not run afterwards. Its variables are `podman_app_name` (also the container name), `podman_app_home`, `podman_app_compose_src`, `podman_app_container`, `podman_app_directories` and `podman_app_files`, see its [defaults](roles/podman_app/defaults/main.yml).

To add an app, create a role `<app>-podman` with the compose template in `templates/docker-compose.yml.j2`, the variables of the app in `defaults/main.yml`, and tasks like those of [whoami-podman](roles/whoami-podman/tasks/main.yml): set the path of the template from `role_path` with `set_fact`, then call `podman_app` with `include_role`. The path has to be set first, otherwise the template is looked up in the `podman_app` role. Then add a play with a tag for the role to `polyxo.yml`.

## Test app (whoami)

The `whoami-podman` role runs [traefik/whoami](https://github.com/traefik/whoami) on `podman1`. Set `whoami_host` (for example in `inventory/my_cluster/group_vars/polyxo/`), then run `ansible-playbook -K polyxo.yml --tags whoami`. Test through a Traefik, with no DNS record needed:

```sh
curl --resolve <host>:80:<address of the Traefik> http://<host>/
```

The router listens on the `web` entrypoint, plain HTTP, because maia's TLS option rejects hosts without a certificate. The labels it sets are the pattern for other apps on polyxo: `traefik.enable=true`, a router rule and entrypoint, `traefik.docker.network=podman1` and `traefik.http.services.<name>.loadbalancer.server.port` with the port of the container.

## Secondary Pi-hole (pihole)

The `pihole-podman` role runs a second [Pi-hole](../pihole/README.md) on polyxo, for when maia's Pi-hole is down. It uses the `podman_app` role and sets itself up from [pihole/values.yaml](../pihole/values.yaml): the image, the upstream DNS servers, the time zone and the FTL settings, so the two cannot drift. [nebula-sync](../pihole/README.md#secondary-pi-hole) in the chart of maia copies the lists, groups and the other settings to it, so the CNAME and host records need no variables here.

Set these in `inventory/my_cluster/group_vars/polyxo/` (see the [sample](inventory/sample/group_vars/polyxo/pihole-podman.yml)), then run `ansible-playbook -K polyxo.yml --tags pihole`:

- `pihole_host`: the host name of the web interface, routed by polyxo's Traefik with a certificate from its ACME resolver. In macvlan mode the labels also give maia a passthrough route to polyxo through [traefik-kop](#routes-from-maia-to-polyxo-traefik-kop), so there is nothing to add to the traefik chart. Add the host to `global.podman.hosts` of the external-dns chart for its DNS record. Without macvlan, add it to `global.podman.hosts` of the traefik chart instead, which creates the passthrough and, with `global.podman.targets`, the record, and not to the external-dns chart.
- `pihole_admin_password`: required, the same as the `admin-password` secret on maia. Keep it in a vault, and do not use spaces or quotes. The role writes it to `/opt/pihole/pihole.env`, readable by root only.
- `pihole_app_pwhash`: the hash of the application password of nebula-sync. Leave it empty to have the role read it from the secret `pihole-app-password` (`pihole_app_secret_name`, in `pihole_app_secret_namespace`, `pihole` by default) with `kubectl` on the machine that runs Ansible, so install the chart and create the secret first, see the [README of the chart](../pihole/README.md#secondary-pi-hole). That needs a kubeconfig for the cluster here. A secret that does not exist leaves nebula-sync with the admin password, and an unreachable cluster fails the play. Set `pihole_app_pwhash_from_cluster: false` to not use the cluster, and set the hash here instead, in a vault. It is written to the same file as the password, and turns on `webserver.api.app_sudo` for the import.
- `pihole_dns_ipv4` (default the address of polyxo) and the optional `pihole_dns_ipv6`: the addresses that port 53 is published on, and so the addresses that clients use as DNS server. It cannot publish on all addresses, as `systemd-resolved` and the DNS of Podman already use port 53 on other addresses of polyxo. The IPv6 address has to be an address of polyxo that does not change.
- `pihole_rev_servers_ipv6`: optional IPv6 reverse DNS servers, `true,<subnet>,<router address>,lan` entries separated by `;`. The role adds them to `dns_revServers` of the chart, which holds the IPv4 ones. Use a router address that polyxo can reach, see the [README of the chart](../pihole/README.md#secondary-pi-hole).
- `pihole_api_port` (default `8443`): the port on `pihole_dns_ipv4` for the HTTPS API with a self-signed certificate, which nebula-sync uses. Only allow maia to reach it if you can, as it is an admin API.
- `pihole_macvlan` (default `false`): give the container its own addresses on the LAN with a macvlan network instead of publishing its ports on polyxo, so that `pihole_dns_ipv4`, `pihole_dns_ipv6` and `pihole_api_port` are not used. The container is also on `podman1`, so Traefik keeps routing `pihole_host`.
  - `pihole_ipv4`: the static IPv4 address of the container, required. Keep it outside the DHCP pool of the router or reserve it there. DNS is on port 53 and the API on `https://<pihole_ipv4>` (port 443, self-signed), so that is the address for the secret of nebula-sync.
  - `pihole_ipv6`: an optional static IPv6 address. It needs `pihole_macvlan_ipv6_subnet` (for example `2001:db8:1::/64`) and `pihole_macvlan_ipv6_gateway` (the router, for example `2001:db8:1::1`). The prefix comes from the ISP, so check it when it changes.
  - `pihole_macvlan_parent`, `pihole_macvlan_ipv4_subnet` and `pihole_macvlan_ipv4_gateway` default to the interface, the subnet and the gateway of the default route of polyxo. `pihole_macvlan_network` (default `lan`) is the name of the macvlan network. Podman does not keep the order of the two networks of the container, so `eth0` can be either of them. With macvlan Pi-hole is therefore not bound to `eth0`: it listens on `pihole_ipv4`, `pihole_ipv6` and loopback only, through `listen-address` and `bind-dynamic`, so its DNS is not open on `podman1`. The role checks that the container has `pihole_ipv4`. `pihole_macvlan_metric` (default `10`) makes the default routes of the macvlan network win over those of `podman1`, so the traffic of the container to the LAN and the internet goes through the router and not through polyxo.
  - polyxo cannot reach the macvlan addresses itself, test them from another host. The network is created once and keeps its options, so remove it (`sudo podman network rm lan`, after removing the container) to change them. Switching an existing container between the two modes probably needs `sudo podman rm -f pihole` first, as `podman-compose up -d` may keep the old container (not checked).
  - On a virtual machine, the virtual switch has to allow a second MAC address on the interface. In Proxmox, a MAC filter or IP filter of the VM firewall would block it.

The container has all capabilities dropped except those that Pi-hole needs (`CHOWN`, `DAC_OVERRIDE`, `FOWNER`, `SETFCAP`, `SETGID`, `SETUID` and `NET_BIND_SERVICE`), a memory limit of `pihole_mem_limit` and a CPU limit of `pihole_cpus`. It does not use `no-new-privileges`, as that disables the file capabilities that Pi-hole gives its FTL binary and port 53 can no longer be bound. The data is in `/opt/pihole/etc-pihole`, and a changed password restarts the container.

- The first start downloads the adlists, and the secondary is only filled with the lists of maia after the first sync of nebula-sync.

## Routes to VMs

The `traefik-podman` role routes hosts that are not containers, such as the Home Assistant VM, with file-provider routes in `dynamic/routes.yml`, one per entry of `traefik_routes`. Set them in `inventory/my_cluster/group_vars/polyxo/traefik-podman.yml`, see the [sample](inventory/sample/group_vars/polyxo/traefik-podman.yml):

```yaml
traefik_routes:
  - name: homeassistant
    host: <host>
    address: <address of the VM>
    port: 8123
```

Every entry needs a `name` (also the name of the router and service), a `host` and an `address`, and `port` defaults to 80. The traffic to the address is plain HTTP. An empty list removes the file. Maia passes the connections for these hosts through to polyxo, see the [Traefik README](../traefik/README.md#passthrough-to-the-podman-host). Polyxo is then the only place that has the certificates, which only works if it can get and renew them while maia holds the floating address, so the challenge must not depend on port 80 reaching polyxo. Use the DNS challenge, with a provider of [Lego](https://go-acme.github.io/lego/dns/). For [TransIP](https://go-acme.github.io/lego/dns/transip/), which needs an account name and the private key file of an API key (created in the TransIP control panel):

```yaml
traefik_acme_dns_provider: transip
traefik_acme_env:
  TRANSIP_ACCOUNT_NAME: <account name>
  TRANSIP_PRIVATE_KEY_PATH: /run/secrets/transip.key
traefik_acme_secrets:
  transip.key: <path of the private key on the machine that runs Ansible>
```

The variables go to `acme.env` in the Traefik home directory, mode `0600`. The files of `traefik_acme_secrets` are copied to `secrets/` there, owned by root with mode `0600`, and mounted read-only in `/run/secrets` of the container. The role recreates the container when either changes. The provider has to be the one that hosts the DNS zone of the host, as Let's Encrypt reads the challenge record from the authoritative nameservers. While the zone is still at Cloudflare, use `traefik_acme_dns_provider: cloudflare` with `CF_DNS_API_TOKEN` in `traefik_acme_env` and no `traefik_acme_secrets`, and switch the variables and run the role again after the move. The certificate in `acme.json` is kept.

Allow the API key or token only the rights it needs (the DNS records of the domain), and keep the credentials out of the repository, for example in an Ansible vault, as whoever controls polyxo can use them to change those DNS records. TransIP may also restrict the API key to whitelisted IP addresses, so whitelist polyxo's public address. Without `traefik_acme_dns_provider` the HTTP challenge is used, which only works while polyxo holds the floating address. The variable names come from the Lego documentation. The route and the Cloudflare DNS challenge work for Home Assistant, the TransIP variables are not tested.

Home Assistant has to trust the proxy, in `configuration.yaml`. It sees polyxo as the direct peer, as maia passes the connection through:

```yaml
http:
  use_x_forwarded_for: true
  trusted_proxies:
    - <address of polyxo>
```

Because maia uses TLS passthrough, it cannot decrypt traffic to inject HTTP `X-Forwarded-*` headers—so by default polyxo sees maia's IP as the client and overwrites `X-Forwarded-For`. Trusting maia's address on polyxo's HTTPS entrypoint enables PROXY Protocol and preserves upstream forwarded headers (such as from a Cloudflare Tunnel in front of maia):

```yaml
traefik_trusted_proxy_ips:
  - <address of maia that polyxo sees>
```

That is the source address of maia towards polyxo, which `ip route get <address of polyxo>` shows on maia and which Cilium uses for pod traffic (not verified on polyxo). Polyxo then appends it to the header, so Home Assistant needs it in `trusted_proxies` too, otherwise it takes that address as the client. Whoever can reach maia directly, such as clients on the LAN, can then put any client address in the header and Home Assistant uses it, which matters if Home Assistant trusts addresses or networks.

Run it with `ansible-playbook -K polyxo.yml --tags traefik`.

## Floating address (keepalived)

The `keepalived` role manages a floating virtual IP pair (VIP), one IPv4 and one IPv6 address, for the Traefik failover between maia (k3s) and polyxo (Podman). Point the DNS records of the apps to the VIPs.

- **VIPs:** `keepalived_vip` and `keepalived_vip6` in `inventory/my_cluster/group_vars/keepalived_vip/keepalived.yml`, required. Copy `inventory/sample/group_vars/keepalived_vip/keepalived.yml` there and set them, the role fails without them. They have to be free addresses in the subnet and the IPv6 prefix of `eth0`, outside the DHCP pool, as both hosts are on that network.
- **Preferred:** maia (priority 100, `keepalived_priority` in `inventory/my_cluster/group_vars/maia/keepalived.yml`)
- **Fallback:** polyxo (priority 50, `inventory/my_cluster/group_vars/polyxo/keepalived.yml`)
- **Health check:** `keepalived_health_check_command`, the `/ping` of the Traefik of the host itself. The default is for polyxo, which publishes Traefik port 8080. Maia sets its own in `group_vars/maia/keepalived.yml`, on the load balancer address of its Traefik.
- **Failover:** automatic when the master becomes unhealthy

```
┌──────────────────────────────────────────┐
│          Clients / Router                │
│      (point the host names to the VIP)   │
└──────────────────┬───────────────────────┘
                   │
                   ▼
         ┌─────────────────┐
         │       VIP       │  ◄── Floating VIP
         │   (keepalived)  │      (owns active)
         └────────┬────────┘
            ┌─────┴─────┐
            ▼           ▼
      ┌────────────┐  ┌────────────────┐
      │    Maia    │  │     Polyxo     │
      │ (Preferred)│  │   (Fallback)   │
      │ Prio: 100  │  │    Prio: 50    │
      ├────────────┤  ├────────────────┤
      │ Traefik    │  │ Traefik        │
      │ (k3s)      │  │ (Podman)       │
      └────────────┘  └────────────────┘
```

Both nodes start in the `BACKUP` state and the priority decides, so a recovered maia takes the VIPs back. The IPv4 and the IPv6 address are two VRRP instances with the same priorities and the same health check, so they move together in practice. They are not in a sync group, as keepalived ignores a weighted health check there. The VRRP instance of IPv6 has no authentication, as VRRP for IPv6 has none, and its first address is the link-local `keepalived_vip6_link_local`, as VRRP for IPv6 requires. The group variables hold the VIPs and their netmasks, the VRRP group IDs and router ID, the health check and the shared authentication password.

Each Traefik has to accept traffic for the VIPs. Polyxo's Traefik publishes ports 80 and 443 on all addresses of the host, so it does as soon as the VIPs are on polyxo. Maia's Traefik is a LoadBalancer service, so the VIPs are set as `externalIPs` in its values and install command, see the [Traefik README](../traefik/README.md#floating-address). Cilium reports external IPs as enabled, but traffic to a VIP on maia's `eth0` has not been tested, so test `curl -k https://<VIP>` while maia holds the VIP.

Deploy it on both hosts:

```sh
ansible-playbook -K maia.yml polyxo.yml --tags keepalived
```

Verify it:

```sh
# On both nodes
systemctl status keepalived
journalctl -u keepalived -f

# The VIPs answer from any client
ping <IPv4 VIP>
ping -6 <IPv6 VIP>

# On the node that owns them
ip addr show eth0 | grep -E "<IPv4 VIP>|<IPv6 VIP>"
```

To simulate a failover, stop keepalived on maia (`systemctl stop keepalived`), check that polyxo has the VIPs (`ip addr show eth0`), then start it again. The VIPs return to maia, as its priority is higher.

The health check is a `vrrp_script` that runs every 2 seconds, needs 2 successes in a row to be healthy (`rise`) and 3 failures in a row to be unhealthy (`fall`), and lowers the priority by 60 (`keepalived_health_check_weight`) when it fails. The weight has to be larger than the gap between the priorities (100 and 50), otherwise a failing maia stays master. If Traefik is down, keepalived lowers the priority and the VIPs move. It only checks the Traefik of its own node, not the tunnel or the containers behind it. The check calls the `/ping` endpoint of Traefik (`--ping`), which the compose file of polyxo enables and the chart of maia has on. I have not run it on either host, so test the command of each host by hand first, as the load balancer address of maia may not answer from the node itself. If the check fails on both hosts, polyxo drops to a priority of 1 and maia to 40, so the VIPs stay on maia and the failover only triggers when maia fails and polyxo is healthy.

Customise it in the group variables with `keepalived_vip`, `keepalived_vip6`, `keepalived_health_check_command`, and the notification scripts `keepalived_notify_master`, `keepalived_notify_backup` and `keepalived_notify_fault`. The priority of a host is in the group variables of its group (`group_vars/maia/keepalived.yml`), as `host_vars` files only apply to hosts with their name, and the hosts here are IP addresses. That is right while each group has one host. A second host in a group would share the priority and health check of the group, so give it a `host_vars` file named after its inventory entry, for example `host_vars/<ip address>.yml`.

Troubleshooting:

- **VIP not on the master:** check that keepalived runs, test the config with `keepalived -t`, check the health check with the command of the host (`keepalived_health_check_command`), and compare the VRRP group IDs in `/etc/keepalived/keepalived.conf`.
- **High failover rate:** raise `keepalived_health_check_rise`, or `keepalived_health_check_timeout` on a slow network.
- **Both nodes claim the VIP:** check that the nodes reach each other, as VRRP heartbeats use protocol 112, which a firewall may drop, then restart keepalived on both.
