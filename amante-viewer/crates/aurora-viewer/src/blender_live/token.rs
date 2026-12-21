//! Path for removing legacy Amante LiveMesh data during uninstall.
//!
//! Active LiveMesh sessions use mutual per-session pairing and never write
//! pairing credentials to disk. This directory exists only for cleanup of
//! data left by older Amante builds.

use std::path::PathBuf;

/// The Amante-owned folder the uninstall flow can remove when requested.
pub(crate) fn folder() -> Option<PathBuf> {
    directories::ProjectDirs::from("org", "Amante", "AmanteViewerAlpha").map(|dirs| dirs.data_local_dir().join("blender-live"))
}
