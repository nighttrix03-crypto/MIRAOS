#!/usr/bin/env bash
# MiraOS 2.0 archiso profile definition.
# Build (on an Arch host with archiso installed):
#   sudo mkarchiso -v -w /tmp/miraos-work -o /tmp/miraos-out packaging/archiso
# The ZDE tree must be staged at packaging/archiso/airootfs/opt/miraos/zde
# (build the release binary first; see packaging/archiso/README.md).

# shellcheck disable=SC2034
iso_name="MiraOS-2.0"
# shellcheck disable=SC2034
iso_label="MIRAOS_2_0_X64"
# shellcheck disable=SC2034
iso_publisher="MiraOS <https://github.com/nighttrix03-crypto/MIRAOS>"
# shellcheck disable=SC2034
iso_application="MiraOS 2.0 Live/Install Media"
# shellcheck disable=SC2034
iso_version="2.0.0"
# shellcheck disable=SC2034
install_dir="arch"
# shellcheck disable=SC2034
buildmodes=('iso')
# shellcheck disable=SC2034
bootmodes=('bios.syslinux' 'uefi.systemd-boot')
# shellcheck disable=SC2034
arch="x86_64"
# shellcheck disable=SC2034
pacman_conf="pacman.conf"
# shellcheck disable=SC2034
airootfs_image_type="squashfs"
# shellcheck disable=SC2034
airootfs_image_tool_options=('-comp' 'zstd' '-Xcompression-level' '15')
# shellcheck disable=SC2034
file_permissions=(
  ["/etc/shadow"]="0:0:400"
  ["/root"]="0:0:750"
  ["/usr/local/bin/miraos-install"]="0:0:755"
  ["/root/customize_airootfs.sh"]="0:0:755"
)
