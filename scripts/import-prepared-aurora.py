"""Import an explicitly prepared upstream merge and regenerate its byte inventory.

The prepared tree must be a Git checkout containing the official release tag.
Renderer, assets, network, world and wearables must match that tag exactly.
This is source synchronization only: it does not publish a build or a download.
"""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tarfile

prepared = Path(sys.argv[1]).resolve()
tag_ref = sys.argv[2]
tag = tag_ref.rsplit("/", 1)[-1]
destination = Path(sys.argv[3] if len(sys.argv) > 3 else "amante-viewer").resolve()


def git(*args):
    return subprocess.check_output(["git", "-C", str(prepared), *args])


def digest(data):
    return hashlib.sha256(data).hexdigest()


assert not git("ls-files", "--unmerged"), "Resolve and stage the merge first"
commit = git("rev-parse", f"{tag_ref}^{{commit}}").decode().strip()
releases = {
    "v0.9.1": "76f7cd150bb6238fbe5eb895e47ee84777896dfe",
    "v0.9.2": "fde838f1234ebfa2848445965f1f90541f0652f6",
    "v0.9.3": "7851d13e61b3f83c7a8ff367f7678fbfd2e3c156",
    "v0.9.6": "019d41a5ba4b87fb2f6e7072ae5c003b31017c26",
    "v0.9.8": "e71e818f136a79219b675a55ea0e4a0ad9996409",
    "v0.9.9": "b630e7391e4454f1d9aec1a2e5b6521f6828858e",
    "v0.9.10": "1c9c39c2c33645fdbcf4351245bc15ee72d8dde9",
    "v0.9.11": "3d1420a932af25ff62be3d22a4c5718e428b8c41",
    "v0.9.13": "e961b7df61c49552773f3bc209d7d80d92a0b16b",
    "v0.9.14": "eed10a2105f72eb22969f02b092923ddfc8bfc6a",
    "v0.9.15": "890909e2858c4c0aee19f29b4de41506fff3622d",
}
assert releases.get(tag) == commit, "Unexpected release"
metadata = {"amante-upstream-manifest.json", "amante-security-manifest.json"}
files = set(git("ls-files", "-z").decode().strip("\0").split("\0")) - metadata
assert all(not Path(p).is_absolute() and ".." not in Path(p).parts for p in files)

# Keep the Amante font migration and maintained Linux bus version compatible
# with the upstream UI tests, session lock, and portal implementation. These are narrowly
# inventoried source adaptations, not renderer or runtime changes.
if tag in ("v0.9.13", "v0.9.14", "v0.9.15"):
    adaptations = [
        (
            "crates/aurora-viewer/src/ui/options/pages/game_controls.rs",
            "ttf_parser::Face::parse(crate::ui::fonts::promptfont(), 0)",
            "amante_fonts::Face::parse(crate::ui::fonts::promptfont(), 0)",
        ),
        (
            "crates/aurora-viewer/src/ui/emoji.rs",
            "ttf_parser::Face<'_>",
            "amante_fonts::Face<'_>",
        ),
        (
            "crates/aurora-viewer/src/ui/emoji.rs",
            "ttf_parser::Face::parse(data.bytes(), data.index)",
            "amante_fonts::Face::parse(data.bytes(), data.index)",
        ),
        (
            "crates/aurora-viewer/src/ui/emoji.rs",
            "ttf_parser::Face::parse(super::fonts::noto_regular(), 0)",
            "amante_fonts::Face::parse(super::fonts::noto_regular(), 0)",
        ),
        (
            "crates/aurora-viewer/src/ui/fonts/fallback.rs",
            "ttf_parser::fonts_in_collection(data).unwrap_or(1).min(64)",
            "amante_fonts::fonts_in_collection(data).unwrap_or(1).min(64)",
        ),
        (
            "crates/aurora-viewer/src/ui/fonts/fallback.rs",
            "ttf_parser::Face::parse(data, i)",
            "amante_fonts::Face::parse(data, i)",
        ),
        (
            "crates/aurora-viewer/src/session_lock.rs",
            '''        let rule = MatchRule::builder()
            .msg_type(Type::Signal)
            .sender(saver.name)?
            .interface(saver.interface)?
            .member("ActiveChanged")?
            .build();
        let changes = MessageStream::for_match_rule(rule, bus, Some(8)).await?;''',
            '''        let rule = MatchRule::builder()
            .msg_type(Type::Signal)
            .sender(saver.name)
            .interface(saver.interface)
            .member("ActiveChanged")
            .build()?;
        let changes = MessageStream::for_match_rule(rule, bus, Some(std::num::NonZeroUsize::new(8).expect("non-zero queue size"))).await?;''',
        ),
        (
            "crates/aurora-viewer/src/imports/file_picker/linux/portal.rs",
            '''        .sender(DESTINATION)?
        .interface(REQUEST)?
        .member("Response")?
        .build();
    let mut responses = MessageStream::for_match_rule(rule, &bus, Some(64)).await?;''',
            '''        .sender(DESTINATION)
        .interface(REQUEST)
        .member("Response")
        .build()?;
    let mut responses = MessageStream::for_match_rule(
        rule,
        &bus,
        Some(std::num::NonZeroUsize::new(64).expect("non-zero queue size")),
    )
    .await?;''',
        ),
        (
            "crates/aurora-viewer/src/updater.rs",
            "                checksum: None,",
            "                sha256: None,",
        ),
    ]
    for name, old, new in adaptations:
        path = prepared / name
        text = path.read_text()
        if text.count(old) == 1:
            path.write_text(text.replace(old, new, 1))
        elif name.endswith("/portal.rs"):
            assert "std::num::NonZeroUsize::new(64)" in text and ".build()?" in text, (
                f"Expected one upstream compatibility point in {name}"
            )
        else:
            assert text.count(new) == 1, f"Expected one upstream compatibility point in {name}"

    path = prepared / "crates/aurora-viewer/src/session_lock.rs"
    text = path.read_text()
    builder_adaptations = [
        (
            "    use zbus::message::Type;\n    use zbus::zvariant::OwnedObjectPath;",
            "    use zbus::OwnedObjectPath;\n    use zbus::message::Type;",
            1,
        ),
        ("zbus::zvariant::OwnedObjectPath", "zbus::OwnedObjectPath", 2),
        ("zbus::connection::Builder::address(bus.address.as_str())?", "zbus::connection::Builder::address(bus.address.as_str())", 4),
        (".name(saver.name)?", ".name(saver.name)", 1),
        ('.name("org.freedesktop.login1")?', '.name("org.freedesktop.login1")', 1),
        (".serve_at(saver.path, FakeSaver(true))?", ".serve_at(saver.path, FakeSaver(true))", 1),
        ('.serve_at("/org/freedesktop/login1", FakeManager)?', '.serve_at("/org/freedesktop/login1", FakeManager)', 1),
        (".serve_at(FAKE_SESSION, FakeSession(true))?", ".serve_at(FAKE_SESSION, FakeSession(true))", 1),
    ]
    for old, new, expected in builder_adaptations:
        if text.count(old) == expected:
            text = text.replace(old, new)
        else:
            assert text.count(new) == expected, f"Expected {expected} compatible zbus API calls in session-lock tests"
    path.write_text(text)

    brand_test_adaptations = [
        (
            "crates/aurora-viewer/src/credentials.rs",
            '["get Aurora Viewer"]',
            '["get Amante Viewer"]',
        ),
        (
            "crates/aurora-viewer/src/credentials.rs",
            '["get Aurora Viewer", "get Aurora Viewer MFA"]',
            '["get Amante Viewer", "get Amante Viewer MFA"]',
        ),
        (
            "crates/aurora-viewer/src/credentials.rs",
            '["remove Aurora Viewer", "remove Aurora Viewer MFA", "read 3"]',
            '["remove Amante Viewer", "remove Amante Viewer MFA", "read 3"]',
        ),
        (
            "crates/aurora-viewer/src/credentials.rs",
            '"service":"Aurora Viewer","grid":"test-grid"',
            '"service":"Amante Viewer","grid":"test-grid"',
        ),
        (
            "crates/aurora-viewer/src/ui/login/carousel.rs",
            'Id::new("amante-family-login-cover")',
            'Id::unique("amante-family-login-cover")',
        ),
    ]
    for name, old, new in brand_test_adaptations:
        path = prepared / name
        text = path.read_text()
        if text.count(old) == 1:
            path.write_text(text.replace(old, new, 1))
        else:
            assert text.count(new) == 1, f"Expected one Amante-specific API or test point in {name}"

# Keep localization keys and protocol identifiers intact. The release's new
# product-owned copy follows the existing Amante identity; author credits do not.
for path in sorted((prepared / "crates/aurora-i18n/locales").glob("*.ftl")):
    lines = path.read_text().splitlines(keepends=True)
    key = ""
    for i, line in enumerate(lines):
        if line and not line[0].isspace() and "=" in line:
            key = line.split("=", 1)[0]
        if not line.lstrip().startswith("#") and not any(word in key for word in ("credit", "author", "license")):
            lines[i] = line.replace("Aurora", "Amante")
    path.write_text("".join(lines))

locale_dir = prepared / "crates/aurora-i18n/locales"
english = (locale_dir / "en.ftl").read_text()
if "livemesh-pairing-code =" in english:
    pairing_translations = {
        "fr.ftl": (
            "livemesh-pairing-code = Code d’association",
            "livemesh-pairing-copy = Copier le code",
            "livemesh-pairing-note = Collez ce code temporaire dans le module complémentaire Amante LiveMesh. Il change au démarrage d’une nouvelle session.",
        ),
        "ja.ftl": (
            "livemesh-pairing-code = ペアリングコード",
            "livemesh-pairing-copy = コードをコピー",
            "livemesh-pairing-note = この一時コードを Amante LiveMesh アドオンに貼り付けてください。新しいセッションを開始するとコードが変わります。",
        ),
    }
    for locale, entries in pairing_translations.items():
        path = locale_dir / locale
        text = path.read_text()
        for entry in entries:
            key = entry.split(" =", 1)[0] + " ="
            count = sum(line.startswith(key) for line in text.splitlines())
            if count == 0:
                text = text.rstrip() + "\n" + entry + "\n"
            else:
                assert count == 1, f"Expected one localized LiveMesh pairing key in {locale}"
        path.write_text(text)

protected = (
    "crates/aurora-render/", "crates/aurora-net/", "crates/aurora-assets/",
    "crates/aurora-viewer/src/scene/", "crates/aurora-viewer/src/world/",
    "crates/aurora-viewer/src/wearable_editor/",
)
security_files = {
    "scripts/package.ps1", "Cargo.lock", "crates/aurora-viewer/Cargo.toml",
    "crates/aurora-viewer/src/ui/emoji.rs",
    "crates/aurora-viewer/src/ui/fonts.rs",
    "crates/aurora-viewer/src/ui/fonts/fallback.rs",
    "crates/aurora-viewer/src/ui/fonts/preview.rs",
    "crates/aurora-viewer/src/system_notify.rs",
    "crates/aurora-viewer/src/slurl_handoff.rs",
    "crates/aurora-viewer/src/ui/options/pages/game_controls.rs",
    "crates/aurora-viewer/src/imports/file_picker/linux/portal.rs",
    "crates/aurora-viewer/src/session_lock.rs",
    "crates/aurora-viewer/src/updater.rs",
}
security_prefixes = ("crates/amante-fonts/", "crates/amante-credentials/")
manifest = {"upstream": commit, "release": tag, "files": {}, "added": {}}
security = {"upstream": commit, "files": {}, "added": {}}
upstream_names = set()
archive = subprocess.Popen(["git", "-C", str(prepared), "archive", tag_ref], stdout=subprocess.PIPE)
with tarfile.open(fileobj=archive.stdout, mode="r|") as tree:
    for entry in tree:
        if not entry.isfile():
            continue
        name = entry.name
        upstream_names.add(name)
        assert name in files, f"Unreviewed upstream deletion: {name}"
        original = tree.extractfile(entry).read()
        actual = (prepared / name).read_bytes()
        if name.startswith(protected) or name == "Cargo.toml":
            assert actual == original, f"Protected runtime differs from official {tag}: {name}"
        original_hash, actual_hash = digest(original), digest(actual)
        baseline = original_hash if name in security_files else actual_hash
        manifest["files"][name] = {"upstream": original_hash, "amante": baseline}
        if name in security_files:
            security["files"][name] = {"base": baseline, "sha256": actual_hash}
assert archive.wait() == 0
for name in sorted(files - upstream_names):
    assert not name.startswith(protected), f"Extra protected runtime file: {name}"
    inventory = security if name.startswith(security_prefixes) else manifest
    inventory["added"][name] = digest((prepared / name).read_bytes())

# Preserve build caches and untracked user data. Remove only previously tracked
# vendor source files that the prepared merge deliberately removed.
old = subprocess.check_output(["git", "-C", str(destination), "ls-files", "-z", "."]).decode().strip("\0").split("\0")
for relative in filter(None, old):
    if relative not in files | metadata:
        (destination / relative).unlink(missing_ok=True)
        parent = (destination / relative).parent
        while parent != destination:
            try:
                parent.rmdir()
            except OSError:
                break
            parent = parent.parent
for name in sorted(files):
    source, target = prepared / name, destination / name
    data = source.read_bytes()
    if not target.exists() or target.read_bytes() != data:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
    target.chmod(source.stat().st_mode & 0o777)
for name, value in (("amante-upstream-manifest.json", manifest), ("amante-security-manifest.json", security)):
    (destination / name).write_text(json.dumps(value, indent=2, sort_keys=True) + "\n")
print(f"Imported {tag} ({commit}); {len(upstream_names)} official files; protected runtime byte-identical.")
