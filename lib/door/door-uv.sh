# shellcheck shell=sh  # a sourced POSIX sh library — no shebang by design
# lib/door/door-uv.sh — a PRIVATE, pinned uv for doors that need one: no admin rights, no
# Homebrew, never touches PATH, shell rc files, or any uv the user already has. Source door.sh
# first (for door_is_tty and the DOOR_PROG/DOOR_INTERACTIVE knobs); this file sources nothing.
#
# door_need_uv: print the path of the pinned private uv and return 0 — installing it on first
# use, but ONLY from an interactive terminal AND with the caller's DOOR_ALLOW_INSTALL=1 — or
# print ONE stderr reason and return 1.
#
# Env knobs (plus door.sh's DOOR_PROG / DOOR_INTERACTIVE / DOOR_ASSUME_TTY):
#   DOOR_HOME        where the private uv lives      (default: ~/.local/share/door-kit)
#   DOOR_ALLOW_INSTALL "1" lets the first-use install run (still interactive-only)
#   DOOR_UV_URL_BASE release download base override  (tests; default: astral-sh's GitHub)
#
# The pin: uv 0.13.9 — the SAME version get-haiggoh/bin/get-haiggoh-tui pins. Every checksum
# below was verified 2026-12-09 from BOTH sources, which agreed exactly:
#   (1) the release's own <asset>.sha256 file
#       (github.com/astral-sh/uv/releases/download/0.13.9/<asset>.sha256)
#   (2) the asset "digest" field of the GitHub API release object
#       (api.github.com/repos/astral-sh/uv/releases/tags/0.13.9)
# The two macOS rows also match get-haiggoh's pin (verified there 2026-11-25). Bump all of it
# together, and re-verify BOTH sources per platform; a platform whose value cannot be
# confirmed by both sources stays OUT of the table.

DOOR_UV_VERSION=0.13.9

_door_uv_sha_for() {  # _door_uv_sha_for <triple> — print the pinned sha256; return 1 (caller
                      # explains) for platforms with no dual-confirmed pin
  case $1 in
    aarch64-apple-darwin)       _uv_sha=5aeca67f2283f75235de40d0bd9c0a5bbc5fce23b6d48b3bf9fa1b2db08382ca ;;
    x86_64-apple-darwin)        _uv_sha=617a3211261b0fc739562f0071aa34e9739797c510208ede8e2977c30903d041 ;;
    aarch64-unknown-linux-gnu)  _uv_sha=0797542018e541a9288855df555c8077eed06f7a47d206362030480e8ecc9f3d ;;
    aarch64-unknown-linux-musl) _uv_sha=37fbb7c5bc66cf99c12aa881949d216181e201dec449772c4329e56487d61179 ;;
    x86_64-unknown-linux-gnu)   _uv_sha=a7fbaff2b9a271d85c1bdb540941090fd1ce011797b4abeb48e4dcd39c2471d5 ;;
    x86_64-unknown-linux-musl)  _uv_sha=58ccf5f1792b8a5a88d01bc910ea131a8b3db4a319a17ad5fad75e0845a3e271 ;;
    *) return 1 ;;
  esac
  printf '%s\n' "$_uv_sha"
}

door_need_uv() {  # print the path of the private pinned uv; 0 = path on stdout,
                  # 1 = not available (ONE reason on stderr)
  _uv_prog=${DOOR_PROG:-door}
  _uv_interactive=${DOOR_INTERACTIVE:-the setup command}
  _uv_home=${DOOR_HOME:-$HOME/.local/share/door-kit}
  _uv_final=$_uv_home/uv-$DOOR_UV_VERSION/uv

  if [ -x "$_uv_final" ]; then
    printf '%s\n' "$_uv_final"
    return 0
  fi

  # Installing means downloading and running a binary: only from a REAL terminal (a non-
  # interactive hook must never fetch anything) AND with the caller's explicit opt-in.
  if ! door_is_tty || [ "${DOOR_ALLOW_INSTALL:-}" != "1" ]; then
    printf '%s\n' \
      "$_uv_prog: needs uv (fetched once, ~20 MB, no admin rights) — run $_uv_interactive" >&2
    return 1
  fi

  if command -v curl >/dev/null 2>&1; then
    _uv_fetcher=curl
  elif command -v wget >/dev/null 2>&1; then
    _uv_fetcher=wget
  else
    printf '%s\n' \
      "$_uv_prog: needs curl or wget to fetch uv once (neither is on PATH) — install one and retry, or run $_uv_interactive" >&2
    return 1
  fi

  _uv_s=$(uname -s 2>/dev/null)
  _uv_m=$(uname -m 2>/dev/null)
  case $_uv_m in arm64) _uv_m=aarch64 ;; esac
  case $_uv_s in
    Darwin)
      _uv_triple=$_uv_m-apple-darwin
      ;;
    Linux)
      _uv_libc=gnu
      case $(ldd --version 2>&1 || true) in *musl*) _uv_libc=musl ;; esac
      if [ "$_uv_libc" = gnu ]; then
        for _uv_l in /lib/ld-musl-*; do
          [ -e "$_uv_l" ] && _uv_libc=musl
        done
      fi
      _uv_triple=$_uv_m-unknown-linux-$_uv_libc
      ;;
    *)
      printf '%s\n' \
        "$_uv_prog: no pinned uv build for $_uv_s/$_uv_m — open an issue, or run $_uv_interactive" >&2
      return 1
      ;;
  esac

  _uv_sha=$(_door_uv_sha_for "$_uv_triple") || {
    printf '%s\n' \
      "$_uv_prog: no checksum-pinned uv build for $_uv_triple — open an issue, or run $_uv_interactive" >&2
    return 1
  }

  if command -v shasum >/dev/null 2>&1; then
    _uv_sumer=shasum
  elif command -v sha256sum >/dev/null 2>&1; then
    _uv_sumer=sha256sum
  else
    printf '%s\n' \
      "$_uv_prog: needs shasum or sha256sum on PATH to verify the uv download — install one and retry, or run $_uv_interactive" >&2
    return 1
  fi

  # Download, verify and extract in a temp dir; the pinned binary reaches its final path only
  # after the checksum passes, via a rename INSIDE the final directory — a half-download or a
  # half-move is therefore never visible at the final path. The subshell keeps the cleanup
  # trap (and every variable) inside this attempt.
  _uv_url=${DOOR_UV_URL_BASE:-https://github.com/astral-sh/uv/releases/download}/$DOOR_UV_VERSION/uv-$_uv_triple.tar.gz
  _uv_tmp=${TMPDIR:-/tmp}/door-uv-install.$$
  rm -rf "$_uv_tmp"
  if ! mkdir -p "$_uv_tmp"; then
    printf '%s\n' \
      "$_uv_prog: cannot create the download dir $_uv_tmp — check TMPDIR space and retry, or run $_uv_interactive" >&2
    return 1
  fi

  if ! (
    trap 'rm -rf "$_uv_tmp"' EXIT
    if [ "$_uv_fetcher" = curl ]; then
      curl -fsSL -o "$_uv_tmp/uv.tar.gz" "$_uv_url" || {
        printf '%s\n' "$_uv_prog: could not download $_uv_url — check the network and retry, or run $_uv_interactive" >&2
        exit 1
      }
    else
      wget -qO- "$_uv_url" > "$_uv_tmp/uv.tar.gz" || {
        printf '%s\n' "$_uv_prog: could not download $_uv_url — check the network and retry, or run $_uv_interactive" >&2
        exit 1
      }
    fi
    case $_uv_sumer in
      shasum)   _uv_got=$(shasum -a 256 "$_uv_tmp/uv.tar.gz") ;;
      sha256sum) _uv_got=$(sha256sum "$_uv_tmp/uv.tar.gz") ;;
    esac
    _uv_got=${_uv_got%%[!0-9a-f]*}
    if [ "$_uv_got" != "$_uv_sha" ]; then
      # wrong checksum: delete the download (the trap), explain, leave NOTHING installed
      printf '%s\n' \
        "$_uv_prog: uv checksum mismatch for uv-$_uv_triple.tar.gz (expected $_uv_sha, got $_uv_got) — download deleted, nothing installed" >&2
      exit 1
    fi
    tar -xzf "$_uv_tmp/uv.tar.gz" -C "$_uv_tmp" || {
      printf '%s\n' "$_uv_prog: could not extract the uv release archive — retry, or run $_uv_interactive" >&2
      exit 1
    }
    _uv_bin=
    for _uv_cand in "$_uv_tmp"/uv-*/uv; do
      [ -f "$_uv_cand" ] && _uv_bin=$_uv_cand && break
    done
    if [ -z "$_uv_bin" ]; then
      printf '%s\n' "$_uv_prog: no uv binary inside the release archive — retry, or run $_uv_interactive" >&2
      exit 1
    fi
    mkdir -p "$_uv_home/uv-$DOOR_UV_VERSION" || {
      printf '%s\n' "$_uv_prog: cannot create $_uv_home/uv-$DOOR_UV_VERSION — check space and retry, or run $_uv_interactive" >&2
      exit 1
    }
    _uv_stage=$_uv_home/uv-$DOOR_UV_VERSION/.uv-stage.$$
    cp "$_uv_bin" "$_uv_stage" && chmod 755 "$_uv_stage" && mv -f "$_uv_stage" "$_uv_final" || {
      rm -f "$_uv_stage"
      printf '%s\n' "$_uv_prog: could not install the uv binary into $_uv_final — check space and retry, or run $_uv_interactive" >&2
      exit 1
    }
    exit 0
  ); then
    return 1
  fi

  printf '%s\n' "$_uv_final"
}
