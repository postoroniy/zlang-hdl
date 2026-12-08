"""Audited VSIX acceptance for the Community ZLang HDL extension."""

from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import warnings
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[2]
EXT = ROOT / "editors" / "vscode" / "zlang-hdl"
TOOLCHAIN = json.loads((EXT / "editor-toolchain.json").read_text(encoding="utf-8"))
PINS = {
    "@vscode/test-electron": TOOLCHAIN["vscodeTestElectron"],
    "@vscode/vsce": TOOLCHAIN["vsce"],
    "esbuild": TOOLCHAIN["esbuild"],
    "vscode-oniguruma": "2.0.1",
    "vscode-textmate": TOOLCHAIN["vscodeTextmate"],
    "playwright": TOOLCHAIN["playwright"],
    "typescript": TOOLCHAIN["typescript"],
}
STATIC_ASSETS = {
    "extension/LICENSE.txt": ROOT / "LICENSE",
    "extension/NOTICE": ROOT / "NOTICE",
    "extension/changelog.md": EXT / "CHANGELOG.md",
    "extension/package.json": EXT / "package.json",
    "extension/language-configuration.json": EXT / "language-configuration.json",
    "extension/readme.md": EXT / "README.md",
    "extension/recommended-settings.json": EXT / "recommended-settings.json",
    "extension/snippets/zlang-hdl.json": EXT / "snippets" / "zlang-hdl.json",
    "extension/syntaxes/zlang.tmLanguage.json": EXT / "syntaxes" / "zlang.tmLanguage.json",
}
GENERATED_RUNTIME = {
    "extension/dist/extension.js",
    "extension/dist/waveform.js",
    "extension/THIRD_PARTY_NOTICES.txt",
}
NATIVE_NOTICE = "extension/THIRD_PARTY_NOTICES_NATIVE.txt"
NATIVE_NOTICE_SOURCE = ROOT / "release" / "native-editor" / "THIRD_PARTY_LICENSES.md"
RUNTIME_PACKAGES = {
    "@isaacs/nonrecursive-glob-match": "1.0.3",
    "balanced-match": "4.0.4",
    "brace-expansion": "5.0.12",
    "minimatch": TOOLCHAIN["minimatch"],
    "semver": "7.8.5",
    "vscode-jsonrpc": "10.0.2",
    "vscode-languageclient": TOOLCHAIN["vscodeLanguageClient"],
    "vscode-languageserver-protocol": "3.18.7",
    "vscode-languageserver-textdocument": "1.0.16",
    "vscode-languageserver-types": "3.18.6",
}
VSIX_NS = "http://schemas.microsoft.com/developer/vsx-schema/2011"
CONTENT_NS = "http://schemas.openxmlformats.org/package/2006/content-types"
MANIFEST_ASSETS = {
    "Microsoft.VisualStudio.Code.Manifest": "extension/package.json",
    "Microsoft.VisualStudio.Services.Content.Details": "extension/readme.md",
    "Microsoft.VisualStudio.Services.Content.Changelog": "extension/changelog.md",
    "Microsoft.VisualStudio.Services.Content.License": "extension/LICENSE.txt",
}
CONTENT_TYPES = {
    ".js": "application/javascript", ".json": "application/json",
    ".md": "text/markdown", ".txt": "text/plain", ".vsixmanifest": "text/xml",
}


class VSIXAuditError(ValueError):
    """The archive or its authoritative source failed the package gate."""


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise VSIXAuditError(message)


def _json(data: bytes) -> dict:
    def unique_pairs(pairs: list[tuple[str, object]]) -> dict:
        result = {}
        for name, value in pairs:
            _require(name not in result, f"duplicate JSON key: {name}")
            result[name] = value
        return result

    try:
        value = json.loads(data, object_pairs_hook=unique_pairs)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise VSIXAuditError(f"invalid JSON: {error}") from error
    _require(isinstance(value, dict), "JSON must be an object")
    return value


def _contributes() -> dict:
    return {
        "languages": [{
            "id": "zlang-hdl", "aliases": ["ZLang HDL", "ZLang"],
            "extensions": [".zhl"], "configuration": "./language-configuration.json",
        }],
        "grammars": [{
            "language": "zlang-hdl", "scopeName": "source.zlang",
            "path": "./syntaxes/zlang.tmLanguage.json",
        }],
        "snippets": [{"language": "zlang-hdl", "path": "./snippets/zlang-hdl.json"}],
        "commands": [],
        "keybindings": [{
            "command": "editor.action.referenceSearch.trigger",
            "key": "shift+f12",
            "when": (
                "editorTextFocus && editorLangId == zlang-hdl && editorHasReferenceProvider"
                " && !inReferenceSearchEditor && !isInEmbeddedEditor"
            ),
        }],
        "configuration": {
            "title": "ZLang HDL",
            "properties": {
                "zlang.lsp.path": {
                    "type": "string", "default": "",
                    "description": (
                        "Direct path or PATH command for the Community zlang-lsp "
                        "executable. Use ${workspaceFolder}/.venv/bin/zlang-lsp "
                        "for a repository checkout."
                    ),
                },
            },
        },
    }


def _validate_native_contributes(contributes: dict) -> None:
    common = copy.deepcopy(contributes)
    commands = common.pop("commands", [])
    breakpoints = common.pop("breakpoints", [])
    debuggers = common.pop("debuggers", [])
    editors = common.pop("customEditors", [])
    menus = common.pop("menus", {})
    keybindings = common.pop("keybindings", [])
    common["keybindings"] = keybindings[:1]
    properties = common.get("configuration", {}).get("properties", {})
    wcp_enabled = properties.pop("zlang.waveform.wcp.enabled", None)
    wcp_port = properties.pop("zlang.waveform.wcp.port", None)
    common["commands"] = []
    _require(common == _contributes(), "incorrect language registration")
    _require(breakpoints == [{"language": "zlang-hdl"}],
             "incorrect source breakpoint registration")
    _require(wcp_enabled == {
        "type": "boolean",
        "default": False,
        "description": (
            "Enable the loopback-only Waveform Control Protocol listener in trusted "
            "workspaces. WCP v0 remains compatible; v1 adds sessions, selections, "
            "cursors, bookmarks and measurements."
        ),
    }, "incorrect WCP enable setting")
    _require(wcp_port == {
        "type": "integer",
        "minimum": 0,
        "maximum": 65535,
        "default": 0,
        "description": "Loopback WCP port. Zero selects an ephemeral port.",
    }, "incorrect WCP port setting")
    _require(
        {item.get("command") for item in commands} == {
            "zlang-hdl.startSimulation",
            "zlang-hdl.switchDebugExample",
            "zlang-hdl.openWaveform",
            "zlang-hdl.openLiveWaveform",
            "zlang-hdl.addTraceSignals",
            "zlang-hdl.addToWaveform",
            "zlang-hdl.saveWaveformSession",
            "zlang-hdl.loadWaveformSession",
            "zlang-hdl.cutWaveformRows",
            "zlang-hdl.copyWaveformRows",
            "zlang-hdl.pasteWaveformRows",
        },
        "incorrect native command registration",
    )
    waveform_scope = (
        "activeCustomEditorId == zlang-hdl.waveform || "
        "activeWebviewPanelId == zlang-hdl.liveWaveform"
    )
    _require(keybindings[1:] == [
        {"command": f"zlang-hdl.{action}WaveformRows", "key": f"ctrl+{key}",
         "mac": f"cmd+{key}", "when": f"webviewFocus && ({waveform_scope})"}
        for action, key in (("cut", "x"), ("copy", "c"), ("paste", "v"))
    ], "incorrect scoped waveform clipboard keybindings")
    for command in commands:
        if command.get("command", "").endswith("WaveformRows"):
            _require(command.get("enablement") == waveform_scope,
                     "waveform clipboard command escaped its editor scope")
    _require(
        len(debuggers) == 1
        and debuggers[0].get("type") == "zlang-hdl"
        and debuggers[0].get("languages") == ["zlang-hdl"]
        and debuggers[0].get("configurationAttributes", {}).get("launch", {}).get("required")
        == ["program", "top"],
        "incorrect debugger registration",
    )
    _require(
        editors == [{
            "viewType": "zlang-hdl.waveform",
            "displayName": "ZLang HDL Waveform",
            "selector": [
                {"filenamePattern": "*.vcd"},
                {"filenamePattern": "*.fst"},
            ],
            "priority": "default",
        }],
        "incorrect waveform editor registration",
    )
    _require(
        menus == {
            "debug/variables/context": [{"command":"zlang-hdl.addToWaveform", "when":"debugType == zlang-hdl", "group":"zlang@1"}],
            "debug/watch/context": [{"command":"zlang-hdl.addToWaveform", "when":"debugType == zlang-hdl", "group":"zlang@1"}],
            "editor/title": [{
            "command": "zlang-hdl.startSimulation",
            "when": "resourceLangId == zlang-hdl",
            "group": "navigation",
        }, {
            "command": "zlang-hdl.saveWaveformSession",
            "when": "activeCustomEditorId == zlang-hdl.waveform",
            "group": "navigation",
        }, {
            "command": "zlang-hdl.loadWaveformSession",
            "when": "activeCustomEditorId == zlang-hdl.waveform",
            "group": "navigation",
        }]},
        "incorrect native editor menu",
    )


def validate_metadata(
    package: dict, *, packaged: bool = False, native: bool = True,
) -> None:
    _require(
        (package.get("publisher"), package.get("name"), package.get("version"))
        == ("postoroniy", "zlang-hdl", "0.1.0"),
        "unexpected extension identity or version",
    )
    _require(package.get("license") == "Apache-2.0", "incorrect license metadata")
    _require(package.get("engines") == {
        "vscode": f"^{TOOLCHAIN['vscodeStable']['version']}"
    }, "incorrect VS Code engine")
    expected_main = "./dist/extension.js" if packaged else "./extension.js"
    _require(package.get("main") == expected_main, "incorrect extension entrypoint")
    _require("activationEvents" not in package, "language activation is contributed automatically")
    _require(package.get("dependencies") == {
        "vscode-languageclient": TOOLCHAIN["vscodeLanguageClient"]
    },
             "incorrect runtime dependency")
    if native:
        _validate_native_contributes(package.get("contributes", {}))
    else:
        _require(package.get("contributes") == _contributes(), "incorrect language registration")
    _require(package.get("capabilities") == {
        "untrustedWorkspaces": {
            "supported": False,
            "description": (
                "The extension starts the configured local zlang-lsp executable "
                "only in a trusted workspace."
            ),
        },
        "virtualWorkspaces": False,
    }, "incorrect workspace capabilities")
    if packaged:
        _require(not package.get("zlangDevelopmentNativeBuild"),
                 "development native build is not a release artifact")
        _require("devDependencies" not in package, "development dependencies shipped")
        _require("files" not in package, "source-only files manifest shipped")
        _require("scripts" not in package, "development scripts shipped")
        _require("overrides" not in package, "build dependency overrides shipped")
    else:
        _require(package.get("overrides", {}).get("minimatch") == TOOLCHAIN["minimatch"],
                 "minimatch override must match the reviewed toolchain")
        _require(package.get("scripts", {}).get("postinstall")
                 == "node test/patch-languageclient.cjs", "missing reviewed client patch")
        _require(package.get("devDependencies") == PINS, "dev dependencies must be pinned")
        _require("extension.js" in package.get("files", []), "entrypoint missing from source files")


def validate_lock(package: dict, lock: dict) -> None:
    _require(lock.get("lockfileVersion") == 3, "expected npm lockfile version 3")
    _require((lock.get("name"), lock.get("version")) == ("zlang-hdl", "0.1.0"),
             "lockfile identity differs from extension")
    packages = lock.get("packages")
    _require(isinstance(packages, dict) and "" in packages, "missing locked packages")
    root = packages[""]
    _require(isinstance(root, dict), "invalid lock root")
    for key in ("name", "version", "license", "devDependencies", "dependencies", "engines"):
        _require(root.get(key) == package.get(key), f"lock root differs for {key}")
    for name, version in PINS.items():
        node = packages.get(f"node_modules/{name}", {})
        _require(node.get("version") == version, f"unlocked direct dependency: {name}")
    runtime_records: dict[str, str] = {}
    for name, node in packages.items():
        if not name:
            continue
        _require(name.startswith("node_modules/") and isinstance(node, dict) and not node.get("link"),
                 f"invalid package record: {name}")
        if name.endswith("node_modules/minimatch"):
            _require(node.get("version") == TOOLCHAIN["minimatch"],
                     "unreviewed minimatch dependency")
        if node.get("dev") is not True:
            runtime_records[name.removeprefix("node_modules/")] = node.get("version")
        _require(isinstance(node.get("version"), str) and bool(re.fullmatch(
            r"[0-9]+\.[0-9]+\.[0-9]+(?:-[0-9A-Za-z.-]+)?", node["version"]
        )), f"unversioned dependency: {name}")
        _require(isinstance(node.get("resolved"), str)
                 and node["resolved"].startswith("https://registry.npmjs.org/"),
                 f"non-registry dependency: {name}")
        _require(isinstance(node.get("integrity"), str) and bool(re.fullmatch(
            r"sha512-[A-Za-z0-9+/]+={0,2}", node["integrity"]
        )), f"dependency lacks integrity: {name}")
    _require(runtime_records == RUNTIME_PACKAGES, "unexpected production dependency closure")


def _xml(data: bytes, label: str) -> ET.Element:
    _require(b"<!DOCTYPE" not in data.upper() and b"<!ENTITY" not in data.upper(),
             f"XML declarations are forbidden: {label}")
    try:
        return ET.fromstring(data)
    except ET.ParseError as error:
        raise VSIXAuditError(f"invalid XML in {label}: {error}") from error


def _validate_xml(
    members: dict[str, bytes], package: dict, *, native: bool = False,
) -> None:
    root = _xml(members["extension.vsixmanifest"], "VSIX manifest")
    ns = {"v": VSIX_NS}
    _require(root.tag == f"{{{VSIX_NS}}}PackageManifest"
             and root.get("Version") == "2.0.0", "incorrect VSIX manifest root")
    identities = root.findall("v:Metadata/v:Identity", ns)
    expected_identity = {
        "Language": "en-US", "Id": "zlang-hdl", "Version": "0.1.0",
        "Publisher": "postoroniy",
    }
    if native:
        expected_identity["TargetPlatform"] = "linux-x64"
    _require(len(identities) == 1 and identities[0].attrib == expected_identity,
             "incorrect VSIX XML identity")
    for name, expected in (("License", "extension/LICENSE.txt"),
                           ("DisplayName", package["displayName"])):
        values = root.findall(f"v:Metadata/v:{name}", ns)
        _require(len(values) == 1 and values[0].text == expected, f"incorrect VSIX XML {name}")
    properties = root.findall("v:Metadata/v:Properties/v:Property", ns)
    by_id = {entry.get("Id"): entry.get("Value") for entry in properties}
    _require(len(properties) == len(by_id), "duplicate VSIX property")
    for name, expected in {
        "Engine": f"^{TOOLCHAIN['vscodeStable']['version']}", "ExtensionDependencies": "",
                           "ExtensionPack": "", "EnabledApiProposals": ""}.items():
        _require(by_id.get(f"Microsoft.VisualStudio.Code.{name}") == expected,
                 f"incorrect VSIX XML {name}")
    targets = root.findall("v:Installation/v:InstallationTarget", ns)
    _require(len(targets) == 1 and targets[0].attrib == {"Id": "Microsoft.VisualStudio.Code"},
             "incorrect VSIX installation target")
    dependencies = root.findall("v:Dependencies", ns)
    _require(len(dependencies) == 1 and len(dependencies[0]) == 0,
             "extension dependencies must remain empty")
    assets = root.findall("v:Assets/v:Asset", ns)
    _require(len(assets) == len(MANIFEST_ASSETS)
             and {item.get("Type"): item.get("Path") for item in assets} == MANIFEST_ASSETS
             and all(item.get("Addressable") == "true" for item in assets),
             "incorrect VSIX asset declarations")
    types = _xml(members["[Content_Types].xml"], "content types")
    _require(types.tag == f"{{{CONTENT_NS}}}Types"
             and {item.get("Extension"): item.get("ContentType") for item in types}
             == CONTENT_TYPES, "incorrect VSIX content types")


def audit_vsix(path: Path) -> dict:
    """Audit without extraction, installation, credentials, or network access."""
    _require(path.stat().st_size <= 32_000_000, "VSIX exceeds package size bound")
    with ZipFile(path) as archive:
        entries = archive.infolist()
        names = [entry.filename for entry in entries]
        _require(len(names) == len(set(names)), "duplicate ZIP entry")
        for entry in entries:
            name = entry.filename
            _require(name == entry.orig_filename and "\\" not in name and "\x00" not in name
                     and not re.match(r"^[A-Za-z]:", name)
                     and all(part not in {"", ".", ".."} for part in name.split("/")),
                     f"unsafe archive path: {name!r}")
            _require(not entry.is_dir() and stat.S_IFMT(entry.external_attr >> 16)
                     in {0, stat.S_IFREG}, f"non-regular ZIP entry: {name}")
            _require(not entry.flag_bits & 1, f"encrypted ZIP entry: {name}")
            entry_limit = 32_000_000 if name.startswith(
                "extension/bin/linux-x64/"
            ) else 600_000
            _require(entry.file_size <= entry_limit, f"oversized ZIP entry: {name}")
        _require(set(STATIC_ASSETS) <= set(names), "missing static extension asset")
        _require(GENERATED_RUNTIME <= set(names), "missing bundled runtime asset")
        _require(not any(name.startswith("extension/node_modules/") for name in names),
                 "node_modules tree shipped")
        _require(not any(name.startswith("extension/vendor/") for name in names),
                 "legacy vendor tree shipped")
        native_binaries = {
            "extension/bin/linux-x64/zlang-debug-adapter",
            "extension/bin/linux-x64/zlang-waveform-indexer",
        }
        present_native = native_binaries & set(names)
        _require(not present_native or present_native == native_binaries,
                 "incomplete native debugger payload")
        native_notice = {NATIVE_NOTICE} if present_native else set()
        allowed = set(STATIC_ASSETS) | GENERATED_RUNTIME | present_native | native_notice | {
            "extension.vsixmanifest", "[Content_Types].xml"
        }
        _require(set(names) == allowed, "unexpected extension payload")
        _require(len(names) <= 22, "VSIX file-count bound exceeded")
        _require(sum(entry.file_size for entry in entries) <= 64_000_000,
                 "expanded VSIX exceeds package bound")
        members = {name: archive.read(name) for name in names}

    package = _json(members["extension/package.json"])
    native = bool(present_native)
    validate_metadata(package, packaged=True, native=native)
    source_package = _json((EXT / "package.json").read_bytes())
    validate_metadata(source_package, native=True)
    validate_lock(source_package, _json((EXT / "package-lock.json").read_bytes()))
    grammar = _json(members["extension/syntaxes/zlang.tmLanguage.json"])
    _require(grammar.get("scopeName") == "source.zlang", "incorrect TextMate scope")
    _validate_xml(members, package, native=native)
    for name, source in STATIC_ASSETS.items():
        if name == "extension/package.json":
            continue
        _require(members[name] == source.read_bytes(), f"packaged bytes differ from source: {name}")
    bundle = members["extension/dist/extension.js"]
    _require(bundle and b"sourceMappingURL=" not in bundle, "invalid bundled runtime")
    waveform = members["extension/dist/waveform.js"]
    _require(waveform and b"sourceMappingURL=" not in waveform,
             "invalid waveform browser asset")
    notices = members["extension/THIRD_PARTY_NOTICES.txt"].decode("utf-8")
    for name, version in RUNTIME_PACKAGES.items():
        _require(f"{name}@{version}" in notices, f"notice omits {name}@{version}")
    text = b"\n".join(members[name] for name in names if name.endswith((".js", ".json", ".md")))
    _require(
        re.search(rb"/home/[A-Za-z0-9._-]+/", text) is None,
        "host-specific path shipped",
    )
    _require(not any(name.endswith((".rs", ".ts", ".map", "Cargo.toml", "Cargo.lock"))
                     for name in names), "native implementation source shipped")
    for name in present_native:
        binary = members[name]
        _require(binary.startswith(b"\x7fELF\x02\x01\x01"),
                 f"native tool is not a Linux x86-64 ELF: {name}")
        _require(b"/home/" not in binary and b"/Users/" not in binary,
                 f"native tool leaks a private build path: {name}")
        status = _json((ROOT / "release/status.json").read_bytes())
        record = next(item for item in status["native_editor"]["executables"]
                      if item["name"] == name.rsplit("/", 1)[-1])
        _require(hashlib.sha256(binary).hexdigest() == record["sha256"]
                 and len(binary) == record["size"],
                 f"native tool differs from reviewed identity: {name}")
    if native:
        _require(members[NATIVE_NOTICE] == NATIVE_NOTICE_SOURCE.read_bytes(),
                 "native third-party notice differs from reviewed inventory")
    return {
        "extension_id": "postoroniy.zlang-hdl", "version": "0.1.0",
        "file_count": len(members), "files": sorted(members),
        "archive_bytes": path.stat().st_size,
        "expanded_bytes": sum(len(value) for value in members.values()),
        "bundle_sha256": hashlib.sha256(bundle).hexdigest(),
        "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
    }


def _source_members() -> dict[str, bytes]:
    """Source-derived fixture with a minimal production runtime tree."""
    members = {name: source.read_bytes() for name, source in STATIC_ASSETS.items()
               if name != "extension/package.json"}
    package = _json((EXT / "package.json").read_bytes())
    package["main"] = "./dist/extension.js"
    package["contributes"].pop("breakpoints", None)
    package["contributes"].pop("debuggers", None)
    package["contributes"].pop("customEditors", None)
    package["contributes"].pop("menus", None)
    package["contributes"]["keybindings"] = [
        binding for binding in package["contributes"]["keybindings"]
        if binding["command"] == "editor.action.referenceSearch.trigger"
    ]
    package["contributes"]["commands"] = []
    package["contributes"]["configuration"]["properties"].pop(
        "zlang.waveform.wcp.enabled", None
    )
    package["contributes"]["configuration"]["properties"].pop(
        "zlang.waveform.wcp.port", None
    )
    for field in ("files", "devDependencies", "scripts", "overrides"):
        package.pop(field, None)
    members["extension/package.json"] = json.dumps(package, indent=2).encode() + b"\n"
    members["extension/dist/extension.js"] = b"module.exports = {};\n"
    members["extension/dist/waveform.js"] = b"(()=>{})();\n"
    members["extension/THIRD_PARTY_NOTICES.txt"] = (
        "\n".join(f"{name}@{version}" for name, version in RUNTIME_PACKAGES.items()) + "\n"
    ).encode()
    manifest = ET.Element(f"{{{VSIX_NS}}}PackageManifest", Version="2.0.0")
    metadata = ET.SubElement(manifest, f"{{{VSIX_NS}}}Metadata")
    ET.SubElement(metadata, f"{{{VSIX_NS}}}Identity", Language="en-US", Id="zlang-hdl",
                  Version="0.1.0", Publisher="postoroniy")
    ET.SubElement(metadata, f"{{{VSIX_NS}}}DisplayName").text = "ZLang HDL"
    ET.SubElement(metadata, f"{{{VSIX_NS}}}License").text = "extension/LICENSE.txt"
    properties = ET.SubElement(metadata, f"{{{VSIX_NS}}}Properties")
    for name, value in {
        "Engine": f"^{TOOLCHAIN['vscodeStable']['version']}", "ExtensionDependencies": "",
                        "ExtensionPack": "", "EnabledApiProposals": ""}.items():
        ET.SubElement(properties, f"{{{VSIX_NS}}}Property",
                      Id=f"Microsoft.VisualStudio.Code.{name}", Value=value)
    installation = ET.SubElement(manifest, f"{{{VSIX_NS}}}Installation")
    ET.SubElement(installation, f"{{{VSIX_NS}}}InstallationTarget", Id="Microsoft.VisualStudio.Code")
    ET.SubElement(manifest, f"{{{VSIX_NS}}}Dependencies")
    assets = ET.SubElement(manifest, f"{{{VSIX_NS}}}Assets")
    for kind, path in MANIFEST_ASSETS.items():
        ET.SubElement(assets, f"{{{VSIX_NS}}}Asset", Type=kind, Path=path, Addressable="true")
    members["extension.vsixmanifest"] = ET.tostring(manifest)
    types = ET.Element(f"{{{CONTENT_NS}}}Types")
    for extension, content_type in CONTENT_TYPES.items():
        ET.SubElement(types, f"{{{CONTENT_NS}}}Default", Extension=extension, ContentType=content_type)
    members["[Content_Types].xml"] = ET.tostring(types)
    return members


class VSCodePackageTests(unittest.TestCase):
    def setUp(self) -> None:
        temporary = tempfile.TemporaryDirectory(prefix="zlang-vsix-audit-test-")
        self.addCleanup(temporary.cleanup)
        self.archive_path = Path(temporary.name) / "test.vsix"

    def archive(self, members: dict[str, bytes] | list[tuple[str | ZipInfo, bytes]]) -> Path:
        entries = list(members.items()) if isinstance(members, dict) else members
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            with ZipFile(self.archive_path, "w") as archive:
                for name, data in entries:
                    archive.writestr(name, data)
        return self.archive_path

    def test_packaged_metadata_rejects_build_dependency_overrides(self) -> None:
        members = _source_members()
        package = _json(members["extension/package.json"])
        package["overrides"] = {"@azure/identity": {"@azure/msal-node": "7.1.2"}}
        with self.assertRaisesRegex(VSIXAuditError, "build dependency overrides shipped"):
            validate_metadata(package, packaged=True, native=False)

    def test_native_metadata_requires_exact_source_breakpoint_language(self) -> None:
        package = _json((EXT / "package.json").read_bytes())
        for registration in (None, [], [{"language": "plaintext"}],
                             [{"language": "zlang-hdl", "when": "false"}]):
            with self.subTest(registration=registration):
                broken = copy.deepcopy(package)
                if registration is None:
                    broken["contributes"].pop("breakpoints", None)
                else:
                    broken["contributes"]["breakpoints"] = registration
                with self.assertRaisesRegex(VSIXAuditError, "source breakpoint registration"):
                    validate_metadata(broken, native=True)

    def test_references_binding_cannot_be_dropped_retargeted_or_unscoped(self) -> None:
        for native in (False, True):
            package = _json((EXT / "package.json").read_bytes())
            if not native:
                package["contributes"] = _contributes()
            validate_metadata(package, native=native)
            for mutation in ("missing", "jump", "global"):
                with self.subTest(native=native, mutation=mutation):
                    broken = copy.deepcopy(package)
                    bindings = broken["contributes"]["keybindings"]
                    if mutation == "missing":
                        bindings.pop(0)
                    elif mutation == "jump":
                        bindings[0]["command"] = "editor.action.goToReferences"
                    else:
                        bindings[0]["when"] = "editorTextFocus"
                    with self.assertRaisesRegex(VSIXAuditError, "language registration"):
                        validate_metadata(broken, native=native)

    def test_playwright_manifest_and_lock_must_match_reviewed_toolchain(self) -> None:
        package = _json((EXT / "package.json").read_bytes())
        lock = _json((EXT / "package-lock.json").read_bytes())
        for dependency, owner in (("playwright", "playwright"), ("vscode-textmate", "vscodeTextmate")):
            self.assertEqual(package["devDependencies"][dependency], TOOLCHAIN[owner])
            altered = copy.deepcopy(package)
            altered["devDependencies"][dependency] = "0.0.1"
            with self.assertRaisesRegex(VSIXAuditError, "dev dependencies must be pinned"):
                validate_metadata(altered, native=True)
            altered_lock = copy.deepcopy(lock)
            altered_lock["packages"][f"node_modules/{dependency}"]["version"] = "0.0.1"
            with self.assertRaisesRegex(VSIXAuditError, f"unlocked direct dependency: {dependency}"):
                validate_lock(package, altered_lock)

    def test_vsce_manifest_and_lock_must_match_reviewed_toolchain(self) -> None:
        package = _json((EXT / "package.json").read_bytes())
        lock = _json((EXT / "package-lock.json").read_bytes())
        self.assertEqual(package["devDependencies"]["@vscode/vsce"], TOOLCHAIN["vsce"])
        validate_metadata(package, native=True)
        validate_lock(package, lock)
        for version in (None, "4.0.0", "4.1.0", "^4.1.1"):
            with self.subTest(version=version):
                altered = copy.deepcopy(package)
                if version is None:
                    altered["devDependencies"].pop("@vscode/vsce")
                else:
                    altered["devDependencies"]["@vscode/vsce"] = version
                with self.assertRaisesRegex(VSIXAuditError, "dev dependencies must be pinned"):
                    validate_metadata(altered, native=True)
        for location in ("", "node_modules/@vscode/vsce"):
            with self.subTest(location=location):
                altered = copy.deepcopy(lock)
                if location:
                    altered["packages"][location]["version"] = "4.1.0"
                else:
                    altered["packages"][location]["devDependencies"]["@vscode/vsce"] = "4.1.0"
                with self.assertRaises(VSIXAuditError):
                    validate_lock(package, altered)

    def test_minimatch_override_and_entire_lock_closure_are_patched(self) -> None:
        package = _json((EXT / "package.json").read_bytes())
        lock = _json((EXT / "package-lock.json").read_bytes())
        validate_metadata(package, native=True)
        validate_lock(package, lock)
        for version in (None, "10.2.6", "^11.0.1"):
            with self.subTest(override=version):
                altered = copy.deepcopy(package)
                if version is None:
                    altered["overrides"].pop("minimatch")
                else:
                    altered["overrides"]["minimatch"] = version
                with self.assertRaisesRegex(VSIXAuditError, "minimatch override"):
                    validate_metadata(altered, native=True)
        for location in ("node_modules/minimatch",
                         "node_modules/@vscode/vsce/node_modules/minimatch"):
            with self.subTest(location=location):
                altered = copy.deepcopy(lock)
                record = copy.deepcopy(lock["packages"]["node_modules/minimatch"])
                record.update(version="10.2.6", dev=True)
                altered["packages"][location] = record
                with self.assertRaisesRegex(VSIXAuditError, "unreviewed minimatch"):
                    validate_lock(package, altered)
        altered = copy.deepcopy(package)
        altered["scripts"].pop("postinstall")
        with self.assertRaisesRegex(VSIXAuditError, "reviewed client patch"):
            validate_metadata(altered, native=True)

    def test_source_metadata_and_lock_are_runtime_pinned(self) -> None:
        if str(ROOT) not in sys.path:
            sys.path.insert(0, str(ROOT))
        from tools.audit_native_editor import NativeEditorAuditError, audit_native_editor

        package = _json((EXT / "package.json").read_bytes())
        lock = _json((EXT / "package-lock.json").read_bytes())
        validate_metadata(package, native=True)
        validate_lock(package, lock)
        self.assertIn("vscode-languageclient", package["dependencies"])
        broken = copy.deepcopy(lock)
        broken["packages"]["node_modules/@vscode/vsce"]["version"] = "3.9.1"
        with self.assertRaises(VSIXAuditError):
            validate_lock(package, broken)
        native = audit_native_editor(ROOT)
        self.assertEqual(native["platform"], "linux-x64")
        self.assertEqual(
            [record["name"] for record in native["executables"]],
            ["zlang-debug-adapter", "zlang-waveform-indexer"],
        )
        run = subprocess.run

        def old_protocol(arguments, **kwargs):
            if arguments[-1] == "--version":
                return subprocess.CompletedProcess(arguments, 0, "obsolete-protocol\n", "")
            return run(arguments, **kwargs)

        with patch("tools.audit_native_editor.subprocess.run", side_effect=old_protocol):
            with self.assertRaisesRegex(NativeEditorAuditError, "protocol mismatch"):
                audit_native_editor(ROOT)

    def test_native_elf_rejects_private_source_locations(self) -> None:
        from tools.audit_native_editor import NativeEditorAuditError, _audit_elf

        header = bytearray(64)
        header[:7] = b"\x7fELF\x02\x01\x01"
        header[16:18] = (3).to_bytes(2, "little")
        header[18:20] = (62).to_bytes(2, "little")
        executable = self.archive_path.with_suffix(".elf")
        for marker in (b"hidden-core/src/runtime.rs", b"debug-adapter/src/example.rs",
                       b"waveform-indexer/src/example.rs", b"/home/example/build"):
            with self.subTest(marker=marker):
                executable.write_bytes(header + marker)
                executable.chmod(0o755)
                with self.assertRaisesRegex(NativeEditorAuditError, "source path"):
                    _audit_elf(executable)

    def test_installation_guide_uses_the_registered_lsp_setting(self) -> None:
        guide = (ROOT / "docs/installing-toolchain.md").read_text(encoding="utf-8")
        extension_guide = (EXT / "README.md").read_text(encoding="utf-8")
        properties = _contributes()["configuration"]["properties"]
        self.assertIn('"zlang.lsp.path"', guide)
        self.assertIn("zlang.lsp.path", extension_guide)
        self.assertIn("zlang.lsp.path", properties)
        self.assertNotIn("zlang.server.path", guide)
        self.assertNotIn("zlang.server.path", extension_guide)
        self.assertIn(
            "https://github.com/postoroniy/zlang-hdl/blob/main/docs/native-debugging.md",
            extension_guide,
        )
        self.assertNotIn("../../../docs/native-debugging.md", extension_guide)

    def test_installation_guide_has_managed_python_wsl_and_verified_tools(self) -> None:
        guide = (ROOT / "docs" / "installing-toolchain.md").read_text(
            encoding="utf-8"
        )
        self.assertIn("uv tool install --python '>=3.12,<3.13'", guide)
        self.assertIn("uv venv --python '>=3.12,<3.13'", guide)
        self.assertIn("## Windows through WSL2", guide)
        self.assertIn("[`release/status.json`](../release/status.json)", guide)
        status = json.loads((ROOT / "release/status.json").read_text(encoding="utf-8"))
        self.assertEqual(
            {tool: status["eda_toolchain"][tool] for tool in ("verilator", "yosys", "z3")},
            {"verilator": "5.053", "yosys": "0.70", "z3": "5.4.2"},
        )
        self.assertNotIn("python3.12", guide)
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        # Exact pins have one owner; the short README routes to that record,
        # while the installation chapter retains the executable checks.
        self.assertIn("release/status.json", readme)
        for command in ("verilator --version", "yosys -V", "sby --version", "z3 --version"):
            self.assertIn(command, guide)

    def test_source_derived_archive_is_accepted_and_hashed(self) -> None:
        path = self.archive(_source_members())
        report = audit_vsix(path)
        self.assertEqual(report["extension_id"], "postoroniy.zlang-hdl")
        self.assertEqual(report["file_count"], len(STATIC_ASSETS) + len(GENERATED_RUNTIME) + 2)
        self.assertEqual(report["sha256"], hashlib.sha256(path.read_bytes()).hexdigest())

    def test_archive_rejects_changed_identity_registration_and_scope(self) -> None:
        for key, value in (("publisher", "someone-else"), ("version", "0.1.1"),
                           ("license", "MIT"), ("contributes", {})):
            with self.subTest(key=key):
                members = _source_members()
                package = _json(members["extension/package.json"])
                package[key] = value
                members["extension/package.json"] = json.dumps(package).encode()
                with self.assertRaises(VSIXAuditError):
                    audit_vsix(self.archive(members))
        members = _source_members()
        grammar = _json(members["extension/syntaxes/zlang.tmLanguage.json"])
        grammar["scopeName"] = "source.other"
        members["extension/syntaxes/zlang.tmLanguage.json"] = json.dumps(grammar).encode()
        with self.assertRaisesRegex(VSIXAuditError, "TextMate scope"):
            audit_vsix(self.archive(members))

    def test_archive_rejects_license_notice_and_source_byte_drift(self) -> None:
        for name in STATIC_ASSETS:
            if name == "extension/package.json":
                continue
            with self.subTest(asset=name):
                members = _source_members()
                members[name] += b"\n"
                with self.assertRaisesRegex(VSIXAuditError, "bytes differ from source"):
                    audit_vsix(self.archive(members))

    def test_archive_rejects_missing_extra_duplicate_and_unsafe_entries(self) -> None:
        members = _source_members()
        missing = dict(members)
        del missing["extension/LICENSE.txt"]
        with self.assertRaisesRegex(VSIXAuditError, "missing static"):
            audit_vsix(self.archive(missing))
        for name in (
            "extension/node_modules/runtime.js", "extension/.env", "extension/test.js",
            "extension/vendor/node_modules/runtime.js", "extension/dist/extension.js.map",
            "extension/extension.js",
            "../escape", "/absolute", "extension/../escape", "extension\\escape", "C:/escape",
        ):
            with self.subTest(name=name):
                with self.assertRaises(VSIXAuditError):
                    audit_vsix(self.archive(list(members.items()) + [(name, b"unexpected")]))
        with self.assertRaisesRegex(VSIXAuditError, "duplicate ZIP"):
            audit_vsix(self.archive(list(members.items()) + [("extension/NOTICE", b"duplicate")]))
        symlink = ZipInfo("extension/LICENSE.txt")
        symlink.create_system = 3
        symlink.external_attr = (stat.S_IFLNK | 0o777) << 16
        with self.assertRaisesRegex(VSIXAuditError, "non-regular"):
            audit_vsix(self.archive(list(missing.items()) + [(symlink, b"../../LICENSE")]))

    def test_archive_rejects_oversized_bundle_and_missing_notice_entry(self) -> None:
        members = _source_members()
        members["extension/dist/extension.js"] = b"x" * 600_001
        with self.assertRaisesRegex(VSIXAuditError, "size bound|oversized ZIP entry"):
            audit_vsix(self.archive(members))
        members = _source_members()
        members["extension/THIRD_PARTY_NOTICES.txt"] = b"incomplete\n"
        with self.assertRaisesRegex(VSIXAuditError, "notice omits"):
            audit_vsix(self.archive(members))

    def test_archive_rejects_corrupt_xml_identity_license_and_entities(self) -> None:
        for old, new, message in ((b'Publisher="postoroniy"', b'Publisher="other"', "XML identity"),
                                  (b'Version="0.1.0"', b'Version="0.1.1"', "XML identity"),
                                  (b"extension/LICENSE.txt", b"extension/NOTICE", "XML License")):
            with self.subTest(replacement=new):
                members = _source_members()
                members["extension.vsixmanifest"] = members["extension.vsixmanifest"].replace(old, new)
                with self.assertRaisesRegex(VSIXAuditError, message):
                    audit_vsix(self.archive(members))
        members = _source_members()
        members["extension.vsixmanifest"] = b'<!DOCTYPE x [<!ENTITY y "z">]><x/>'
        with self.assertRaisesRegex(VSIXAuditError, "XML declarations"):
            audit_vsix(self.archive(members))


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if len(arguments) != 1:
        print("Usage: python tests/editor/test_vscode_package.py PATH.vsix", file=sys.stderr)
        return 2
    try:
        report = audit_vsix(Path(arguments[0]))
    except (VSIXAuditError, BadZipFile, OSError, RuntimeError) as error:
        print(f"VSIX audit failed: {error}", file=sys.stderr)
        return 1
    print(json.dumps(report, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
