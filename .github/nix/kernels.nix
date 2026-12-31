{ pkgs, series, umlKernel ? null }:
let
  inherit (pkgs) lib;
  pin = (builtins.fromJSON (builtins.readFile ./kernels.json)).${series};
  kernel = pkgs.linuxKernel.kernels.${pin.package};
  uml = umlKernel != null;
  required = [
    "KEYS" "KEY_DH_OPERATIONS" "ASYMMETRIC_KEY_TYPE"
    "ASYMMETRIC_PUBLIC_KEY_SUBTYPE" "X509_CERTIFICATE_PARSER"
    "PKCS7_MESSAGE_PARSER" "PKCS8_PRIVATE_KEY_PARSER"
    "CRYPTO_USER_API_HASH" "CRYPTO_USER_API_SKCIPHER"
    "CRYPTO_USER_API_AEAD" "CRYPTO_RSA" "CRYPTO_AES" "CRYPTO_DES"
    "CRYPTO_CBC" "CRYPTO_ECB" "CRYPTO_CTR" "CRYPTO_CCM" "CRYPTO_GCM"
    "CRYPTO_CMAC" "CRYPTO_HMAC" "CRYPTO_MD4" "CRYPTO_MD5"
    "CRYPTO_SHA1" "CRYPTO_SHA256" "CRYPTO_SHA512" "CRYPTO_SHA3"
    "INET" "IPV6" "NET_NS" "VETH" "BRIDGE"
    "CFG80211" "MAC80211" "MAC80211_HWSIM" "NLMON" "VLAN_8021Q"
    "RFKILL" "SECURITYFS" "CGROUPS"
  ] ++ (if uml then [
    "UML_TIME_TRAVEL_SUPPORT" "HOSTFS" "DEBUG_FS" "DEVTMPFS_MOUNT"
  ] else [ "FUSE_FS" "VIRTIO_FS" ]);
in
assert kernel.version == pin.version;
{
  inherit kernel;
  config = pkgs.runCommand "checked-linux-config-${pin.version}" {} ''
    cp ${if uml then "${umlKernel}/config" else kernel.configfile} .config
    ${lib.concatMapStringsSep "\n" (option: ''
      if ! grep -Eq '^CONFIG_${option}=[ym]$' .config; then
        echo 'Missing kernel feature: CONFIG_${option}' >&2
        exit 1
      fi
    '') required}
    cp .config "$out"
  '';
}
