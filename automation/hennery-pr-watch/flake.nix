{
  description = "Deterministic PR follow-ups with scoped GitHub snapshots and Hennery workers";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/f83fc3c307e74bc5fd5adb7eb6b8b13ffd2a36e1";
  outputs = {nixpkgs, ...}: let
    eachSystem = nixpkgs.lib.genAttrs ["aarch64-linux" "x86_64-linux" "aarch64-darwin"];
  in {
    packages = eachSystem (system: let
      pkgs = import nixpkgs {inherit system;};
    in {default = pkgs.runCommand "hennery-pr-watch" {} ''
      mkdir -p $out/bin $out/lib
      cp ${./watch.py} $out/lib/watch.py
      cp ${./source.py} $out/lib/source.py
      cp ${./policy.py} $out/lib/policy.py
      cp ${./worker.md} $out/lib/worker.md
      cp ${../hennery-assistant/assistant.py} $out/lib/assistant.py
      cp ${../hennery-assistant/store.py} $out/lib/store.py
      cp ${../hennery-assistant/schema.sql} $out/lib/schema.sql
      cp ${../hennery-assistant/runner.py} $out/lib/runner.py
      cat > $out/bin/hennery-pr-watch <<EOF
      #!${pkgs.bash}/bin/bash
      exec ${pkgs.python3}/bin/python3 $out/lib/watch.py "\$@"
      EOF
      cat > $out/bin/hennery-pr-source <<EOF
      #!${pkgs.bash}/bin/bash
      exec ${pkgs.python3}/bin/python3 $out/lib/source.py "\$@"
      EOF
      chmod +x $out/bin/*
      $out/bin/hennery-pr-watch --help >/dev/null
      $out/bin/hennery-pr-source --help >/dev/null
    '';});
    devShells = eachSystem (system: let
      pkgs = import nixpkgs {inherit system;};
    in {default = pkgs.mkShell {packages = [pkgs.python3];};});
  };
}
