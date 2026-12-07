{
  description = "Persistent personal Assistant using scoped external Hennery MCP";
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/f83fc3c307e74bc5fd5adb7eb6b8b13ffd2a36e1";
  outputs = {nixpkgs, ...}: let
    eachSystem = nixpkgs.lib.genAttrs ["aarch64-linux" "x86_64-linux" "aarch64-darwin"];
  in {
    packages = eachSystem (system: let
      pkgs = import nixpkgs {inherit system;};
    in {default = pkgs.runCommand "hennery-assistant" {} ''
      mkdir -p $out/bin $out/lib
      cp ${./assistant.py} $out/lib/assistant.py
      cp ${./store.py} $out/lib/store.py
      cp ${./schema.sql} $out/lib/schema.sql
      cp ${./alias.py} $out/lib/alias.py
      cp ${./runner.py} $out/lib/runner.py
      cat > $out/bin/hennery-assistant <<EOF
      #!${pkgs.bash}/bin/bash
      exec ${pkgs.python3}/bin/python3 $out/lib/assistant.py "\$@"
      EOF
      chmod +x $out/bin/hennery-assistant
      cat > $out/bin/hennery-assistant-alias <<EOF
      #!${pkgs.bash}/bin/bash
      exec ${pkgs.python3}/bin/python3 $out/lib/alias.py "\$@"
      EOF
      chmod +x $out/bin/hennery-assistant-alias
    '';});
    devShells = eachSystem (system: let
      pkgs = import nixpkgs {inherit system;};
    in {default = pkgs.mkShell {packages = [pkgs.python3 pkgs.shellcheck];};});
  };
}
