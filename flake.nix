{
  description = "TokenBurn: local OpenAI Codex usage dashboard";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
    in
    {
      packages = forAllSystems (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
          python = pkgs.python313.withPackages (ps: [ ps.textual ]);
        in
        {
          default = pkgs.writeShellApplication {
            name = "tokenburn";
            runtimeInputs = [ python ];
            text = ''
              export PYTHONPATH="${./src}''${PYTHONPATH:+:$PYTHONPATH}"
              exec ${python}/bin/python -m tokenburn "$@"
            '';
          };
        }
      );

      apps = forAllSystems (system: {
        default = {
          type = "app";
          program = "${self.packages.${system}.default}/bin/tokenburn";
          meta.description = "Local OpenAI Codex usage dashboard";
        };
      });

      checks = forAllSystems (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
          python = pkgs.python313.withPackages (ps: [
            ps.pytest
            ps.textual
          ]);
          source = pkgs.lib.cleanSource ./.;
        in
        {
          default = pkgs.runCommand "tokenburn-tests" { nativeBuildInputs = [ python ]; } ''
            cp -r ${source} source
            chmod -R u+w source
            cd source
            export PYTHONPATH="$PWD/src"
            pytest
            touch "$out"
          '';
        }
      );

      devShells = forAllSystems (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
        in
        {
          default = pkgs.mkShell {
            packages = [
              (pkgs.python313.withPackages (ps: [
                ps.pytest
                ps.textual
              ]))
            ];
          };
        }
      );
    };
}
