{ lib, python3Packages, fetchurl, e2fsprogs, util-linux }:
let
  py = python3Packages;
  # Nixpkgs can default to SDK 2.x; use the universal SDK wheel from our lock.
  lock = builtins.fromTOML (builtins.readFile ./uv.lock);
  sdk = lib.findFirst (p: p.name == "mcp") (throw "missing MCP SDK") lock.package;
  wheel = builtins.head sdk.wheels;
  mcp = py.buildPythonPackage {
    pname = sdk.name;
    inherit (sdk) version;
    format = "wheel";
    src = fetchurl {
      inherit (wheel) url;
      sha256 = lib.removePrefix "sha256:" wheel.hash;
    };
    dependencies = with py; [
      anyio httpx httpx-sse jsonschema pydantic pydantic-settings pyjwt
      cryptography python-multipart sse-starlette starlette typing-extensions
      typing-inspection uvicorn
    ];
    pythonImportsCheck = [ "mcp.server.fastmcp" ];
  };
in
py.buildPythonApplication {
  pname = "bobr-qemu-mcp";
  version = "0.1.0";
  pyproject = true;
  src = lib.fileset.toSource {
    root = ./.;
    fileset = lib.fileset.unions [
      ./pyproject.toml ./LICENSE-MIT ./LICENSE-APACHE
      (lib.fileset.fileFilter (f: f.hasExt "py") ./bobr_qemu_mcp)
      (lib.fileset.fileFilter (f: f.hasExt "py") ./tests)
    ];
  };
  build-system = [ py.hatchling ];
  dependencies = [ mcp py.pillow py.uvicorn ];
  makeWrapperArgs = [ "--prefix" "PATH" ":" (lib.makeBinPath [ e2fsprogs ]) ];
  nativeCheckInputs = [ py.pytestCheckHook py.pytest-asyncio e2fsprogs util-linux ];
  postPatch = ''
    patchShebangs --build tests/fake_qemu.py
  '';
  pythonImportsCheck = [ "bobr_qemu_mcp.server" ];
  meta = {
    mainProgram = "bobr-qemu-mcp";
    platforms = [ "x86_64-linux" ];
    license = [ lib.licenses.mit lib.licenses.asl20 ];
  };
}
