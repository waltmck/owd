{ pkgs, kernel, vwifiSrc, configScript }:
pkgs.gcc15Stdenv.mkDerivation {
  pname = "owd-uml";
  inherit (kernel) src version;
  patches = pkgs.lib.optional (kernel.version == "6.6.164")
    ./revert-32d0b58079ed.patch;
  nativeBuildInputs = with pkgs; [ bc bison flex perl ];
  hardeningDisable = [ "all" ];
  dontStrip = true;
  postPatch = ''
    patchShebangs scripts arch/um
    # Older UML Makefiles assume Bash is installed in /bin.
    substituteInPlace arch/um/Makefile --replace-quiet 'SHELL := /bin/bash' 'SHELL := bash'
    # The Nix compiler wrapper adds libc with -idirafter. UML host tools
    # need the system headers before the kernel's private headers.
    substituteInPlace arch/um/Makefile --replace-fail '-D_FILE_OFFSET_BITS=64' \
      '-D_FILE_OFFSET_BITS=64 -isystem ${pkgs.glibc.dev}/include'
  '';
  configurePhase = ''
    export ARCH=um SUBARCH=x86_64
    make x86_64_defconfig
    sh ${configScript}
    # vwifi links against the virtio core even with local radios.
    scripts/config --disable SMP --disable GCC_PLUGINS \
      --disable LD_SCRIPT_DYN_RPATH --disable DEBUG_INFO_DWARF_TOOLCHAIN_DEFAULT \
      --enable DEBUG_INFO_NONE --enable VIRTIO_UML \
      --enable MODULES --enable DEBUG_FS --enable BRIDGE --enable CRYPTO_SHA3 \
      --set-str EXTRA_FIRMWARE_DIR ${pkgs.wireless-regdb}/lib/firmware
    make olddefconfig
  '';
  buildPhase = ''
    make -j"$NIX_BUILD_CORES" linux modules
    cp -r ${vwifiSrc} vwifi
    chmod -R u+w vwifi
    make -j"$NIX_BUILD_CORES" M="$PWD/vwifi" modules
  '';
  installPhase = ''
    install -Dm755 linux "$out/linux"
    install -m644 .config "$out/config"
    install -m644 vwifi/vwifi.ko "$out/vwifi.ko"
  '';
}
