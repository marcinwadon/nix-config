{
  lib,
  stdenvNoCC,
  fetchurl,
}:
# hennery (https://github.com/marcinwadon/hennery): the agent-session collector
# + per-machine host. Repackages the signed release archives as-is; it is NOT
# built from source here.
#
# A bump is one edit, all in this file: `version` and the three `sha256`s below.
# Take the hashes from the release's SHA256SUMS, and only after running the
# README's "Verify a release installer before running it" block adapted to the
# archives (signed tag from fingerprint F26C7F594DFE84D131703AFC23E5A318AE8D2861,
# then `gh attestation verify` of SHA256SUMS and of each archive). The hex is
# kept exactly as SHA256SUMS prints it so the two can be compared by eye.
#
# v0.3.5: tag object signed by the pinned fingerprint, source commit
# 45065d7cb58832fc9299abb5984c43f574216341; SHA256SUMS and all three archives
# carry a Sigstore provenance attestation for release.yml@refs/tags/v0.3.5.
let
  version = "0.3.5";

  archives = {
    aarch64-darwin = {
      target = "aarch64-apple-darwin";
      sha256 = "f7bdce54eeb6e6a1565cb1c585150ed498d5b8614a661907f3cb67b2b8bb9008";
    };
    aarch64-linux = {
      target = "aarch64-unknown-linux-musl";
      sha256 = "9b170283baf7d09fc487a4fb5419c66fee7d5b4ad9a46ca740f07a38a6df9a7b";
    };
    x86_64-linux = {
      target = "x86_64-unknown-linux-musl";
      sha256 = "3d330f3702c573c1a7b3f3b3de7985fe536bdb6ba17438604ae7fabff06dea3e";
    };
  };

  system = stdenvNoCC.hostPlatform.system;
  archive = archives.${system} or (throw "hennery: no release archive for ${system}");
in
  stdenvNoCC.mkDerivation {
    pname = "hennery";
    inherit version;

    src = fetchurl {
      url = "https://github.com/marcinwadon/hennery/releases/download/v${version}/hennery-${archive.target}.tar.xz";
      inherit (archive) sha256;
    };

    dontConfigure = true;
    dontBuild = true;

    # The darwin binary is codesigned, and fixup (strip, install_name/patchelf
    # rewrites) would invalidate the signature. The Linux ones are static musl
    # and need nothing from fixup either, so it is off everywhere: the installed
    # binary stays byte-identical to the one in the attested archive.
    dontFixup = true;

    installPhase = ''
      runHook preInstall
      install -Dm755 hennery "$out/bin/hennery"
      install -Dm644 -t "$out/share/doc/hennery" LICENSE README.md CHANGELOG.md THIRD-PARTY-NOTICES.txt
      runHook postInstall
    '';

    meta = {
      description = "Collector and per-machine host for coding-agent sessions";
      homepage = "https://github.com/marcinwadon/hennery";
      license = lib.licenses.agpl3Only;
      sourceProvenance = [lib.sourceTypes.binaryNativeCode];
      platforms = builtins.attrNames archives;
      mainProgram = "hennery";
    };
  }
