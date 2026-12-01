"""What a command does to the guarded folders: reads of the browser profile (R3), writes to the data folder (R5),
the run marker and the config (R4)."""

import glob
import os
import re
from fnmatch import fnmatch
from itertools import takewhile

import guard_paths
import guard_shell
import guard_tools

PRINTERS, GREP_TOOLS = set("echo printf test [ [[ true :".split()), {"grep", "egrep", "fgrep", "rg", "ag"}
TREE_READERS = {"tar", "rsync", "rg", "ag", "tree", "git", "ln", "7z"}  # walk a folder: always, or with these flags
RECURSIVE = {
    "cp": "rRa",
    "scp": "r",
    "ls": "R",
    "du": "a",
    "grep": "rR",
    "egrep": "rR",
    "fgrep": "rR",
    "zip": "r",
    "diff": "r",
}
FIND_ACTIONS = {"-delete", "-exec", "-execdir", "-ok", "-okdir"}
REMOVERS = {"rm", "rmdir", "unlink", "mv", "shred", "truncate", "dd", "trash", "trash-put", "gio"}
WRITERS, INPLACE = {"cp", "scp", "tee", "install", "ln", "rsync"}, {"sed", "perl", "ruby", "gawk", "awk"}
EDITORS = {"sponge", "patch", "ed", "ex", "vi", "vim", "nvim", "rename"}  # write (or rename) every file they name
SQUEEZERS = {
    "gzip",
    "gunzip",
    "pigz",
    "bzip2",
    "bunzip2",
    "xz",
    "unxz",
    "lzma",
    "unlzma",
    "lzip",
    "zstd",
    "unzstd",
    "lz4",
    "unlz4",
}
SQUEEZED = re.compile(r"\.(gz|bz2|xz|lzma|lz|zst|lz4)$")  # what gunzip x.gz writes: x
PROFILE_REASON = (
    "the qa-sdet browser profile folder holds the signed-in QA session (cookies); only qa-mem browser-open "
    "(playwright-cli open --profile <main profile>) may use it"
)


# ---------- paths: the profile (R3), the data folder (R5), the config (R4) ----------
_GREP_SHORT_VAL = set("efmABCdD")
_GREP_SAFE_LONG = set(
    "--extended-regexp --fixed-strings --basic-regexp --perl-regexp --ignore-case --no-ignore-case "
    "--word-regexp --line-regexp --count --files-without-match --files-with-matches --only-matching "
    "--quiet --silent --no-messages --invert-match --line-number --with-filename --no-filename "
    "--text --initial-tab --null --null-data --byte-offset --line-buffered --version --help".split()
)
_RECURSIVE_LONG = {
    "cp": (("--recursive", 5), ("--archive", 5)),
    "ls": (("--recursive", 5),),
    "du": (("--all", 5),),
    "grep": (("--recursive", 5), ("--dereference-recursive", 5)),
    "egrep": (("--recursive", 5), ("--dereference-recursive", 5)),
    "fgrep": (("--recursive", 5), ("--dereference-recursive", 5)),
    "zip": (("--recurse-paths", 5),),
    "diff": (("--recursive", 5),),  # -N prints a file the other side lacks whole
}


def _long_is(opt, full, min_len=5):
    """Match a GNU getopt_long unambiguous option prefix (`--reg` -> `--regexp`)."""
    return len(opt) >= min_len and full.startswith(opt)


_WALK_ACTIONS = ("rec", "deref")  # -d recurse, and ugrep's -d dereference-recurse (-R)


def grep_parse(rest):
    """(has_pat, pos, pat_files, recursive, unknown_long) for grep/rg/ag options, handling GNU prefixes, bundles and `--`."""
    has_pat, pos, pat_files, rec, unknown_long, end, pending = False, [], [], False, False, False, None
    for a in rest:
        if end:
            pos.append(a)
        elif pending is not None:
            if pending == "f":
                pat_files.append(a)
            elif pending == "d" and a.startswith(_WALK_ACTIONS):
                rec = True
            pending = None
        elif a == "--":
            end = True
        elif a.startswith("--"):
            opt, eq, val = a.partition("=")
            if _long_is(opt, "--regexp", 5) or _long_is(opt, "--file", 4):
                has_pat = True
                if _long_is(opt, "--file", 4):
                    if eq:
                        pat_files.append(val)
                    else:
                        pending = "f"
                elif not eq:
                    pending = "v"
            elif _long_is(opt, "--recursive", 5) or _long_is(opt, "--dereference-recursive", 5):
                rec = True
            elif _long_is(opt, "--directories", 5):
                if eq:
                    rec = rec or val.startswith(_WALK_ACTIONS)
                else:
                    pending = "d"
            elif opt in _GREP_VAL_OPTS:
                if not eq:
                    pending = "v"
            elif opt not in _GREP_SAFE_LONG:
                unknown_long = True
        elif a.startswith("-") and len(a) > 1:
            for idx, c in enumerate(a[1:]):
                if c in _GREP_SHORT_VAL:
                    val = a[idx + 2 :]
                    if c == "e":
                        has_pat = True
                        if not val:
                            pending = "v"
                    elif c == "f":
                        has_pat = True
                        if val:
                            pat_files.append(val)
                        else:
                            pending = "f"
                    elif c == "d":
                        if val:
                            rec = rec or val.startswith(_WALK_ACTIONS)
                        else:
                            pending = "d"
                    elif not val:
                        pending = "v"
                    break
                if c in "rR":
                    rec = True
        else:
            pos.append(a)
    return has_pat, pos, pat_files, rec, unknown_long


def _target_dirs(rest):
    """Every -t / --target-directory value (incl. glued -t/dir, bundled -ft/dir, and GNU --target prefixes)."""
    dirs, skip, end = [], False, False
    for a in rest:
        if end:
            break
        if skip:
            dirs.append(a)
            skip = False
        elif a == "--":
            end = True
        elif a.startswith("--"):
            opt, eq, val = a.partition("=")
            if _long_is(opt, "--target-directory", 5):
                if eq:
                    dirs.append(val)
                else:
                    skip = True
        elif a.startswith("-") and len(a) > 1:
            for idx, c in enumerate(a[1:]):
                if c == "t":
                    if val := a[idx + 2 :]:
                        dirs.append(val)
                    else:
                        skip = True
                    break
                if c in "SmogZ":
                    break  # another value-taking short option consumes the rest of the cluster
    return dirs


def tar_dirs(rest):
    """tar's -C / --directory folders (glued -Cdir, bundled -xzC dir, --dir= prefixes; bsdtar's --cd)."""
    dirs, skip = [], False
    for a in rest:
        if skip:
            dirs.append(a)
            skip = False
        elif a == "--":
            break
        elif a.startswith("--"):
            opt, eq, val = a.partition("=")
            if _long_is(opt, "--directory", 5) or opt == "--cd":
                if eq:
                    dirs.append(val)
                else:
                    skip = True
        elif m := re.match(r"-[A-Za-z]*?C(.*)", a, re.S):  # the first C takes the rest, as getopt reads -xCaC/x
            if m.group(1):
                dirs.append(m.group(1))
            else:
                skip = True
    return dirs


def py_module(name, rest):
    """(module, its arguments) of `python -m <module> …` (-m<module>, -Im, after python's own options), else None."""
    if not re.fullmatch(r"python[\d.]*", name):
        return None
    skip = False
    for k, a in enumerate(rest):
        if skip:
            skip = False
        elif m := re.fullmatch(r"-[A-Za-z]*m(.*)", a, re.S):
            return (m.group(1), rest[k + 1 :]) if m.group(1) else ((rest[k + 1 : k + 2] or [""])[0], rest[k + 2 :])
        elif a in ("-X", "-W", "--check-hash-based-pycs"):  # their value is the next word
            skip = True
        elif not a.startswith("-"):
            return None  # a script file
    return None


def _py_archive(name, rest, flag):
    """The positional words of `python -m zipfile|tarfile` given -e/--extract (flag "e") or -c/--create ("c")."""
    mod, args = py_module(name, rest) or ("", [])
    full = "--extract" if flag == "e" else "--create"
    if mod not in ("zipfile", "tarfile") or not any(
        a == f"-{flag}" or (len(a) > 2 and full.startswith(a.split("=", 1)[0])) for a in args
    ):
        return None
    return [a for a in args if not a.startswith("-")]


CPIO_VALUED, CPIO_LONG_VALUED = "CDEFHIMOR", {"--directory", "--file", "--format", "--owner", "--pattern-file"}
AR_LONG_VALUED = ("--plugin", "--target", "--output", "--record-libdeps")


def cpio_mode(rest):
    """cpio's mode: i (copy-in, unpacks), o (copy-out, writes an archive), p (pass-through, copies), or ''."""
    for a in takewhile(lambda x: x != "--", rest):
        if a.startswith("--"):
            opt = a.split("=", 1)[0]
            for full, mode in (("--extract", "i"), ("--create", "o"), ("--pass-through", "p")):
                if _long_is(opt, full, 4):
                    return mode
        elif a.startswith("-"):
            for c in a[1:]:
                if c in "iop":
                    return c
                if c in CPIO_VALUED:
                    break
    return ""


def ar_words(rest):
    """ar's key (its operation and modifiers, a dash or not) and the words after it, its long options aside."""
    words, skip = [], False
    for a in rest:
        if skip:
            skip = False
        elif a.startswith("--"):
            skip = "=" not in a and any(_long_is(a, f, 5) for f in AR_LONG_VALUED)
        else:
            words.append(a)
    return (words[0].lstrip("-"), words[1:]) if words else ("", [])


def unpack_dirs(name, rest):
    """Folders an archiver unpacks into (tar x -C, unzip -d, 7z x -o, python -m zipfile|tarfile -e), or None when it
    doesn't unpack."""
    if (pos := _py_archive(name, rest, "e")) is not None:  # -e <archive> <folder>; tarfile's folder defaults to .
        return pos[1:] or ["."]
    if name == "cpio":
        mode = cpio_mode(rest)
        if mode not in ("i", "p"):
            return None
        dirs = short_values(rest, CPIO_VALUED, "D") + long_values(rest, "--directory", 5)
        dest = pos_args(rest, {"-" + c for c in CPIO_VALUED} | CPIO_LONG_VALUED)[:1] if mode == "p" else []
        return dirs + dest or ["."]
    if name == "ar":
        return (long_values(rest, "--output", 5) or ["."]) if "x" in ar_words(rest)[0] else None
    first, pos0 = next((a for a in rest if a != "--"), ""), next((a for a in rest if not a.startswith("-")), "")
    old_tar = name in ("tar", "bsdtar") and bool(first) and not first.startswith("-") and "x" in first
    if not (
        name == "unzip"
        or old_tar
        or (
            name in ("tar", "bsdtar")
            and any(re.match(r"-[A-Za-z]*x", a) or _long_is(a, "--extract", 5) or a == "--get" for a in rest)
        )
        or (name in ("7z", "7za") and pos0 in ("x", "e"))
    ):
        return None
    if name == "unzip":
        dirs = guard_shell.opt_values(rest, "-d") + [a[2:] for a in rest if a.startswith("-d") and len(a) > 2]
    elif name.startswith("7z"):
        dirs = guard_shell.opt_values(rest, "-o") + [a[2:] for a in rest if a.startswith("-o") and len(a) > 2]
    else:
        dirs = tar_dirs(rest)
        if old_tar and "C" in first:
            dirs += [a for a in rest[rest.index(first) + 1 :] if not a.startswith("-")]
    return dirs or ["."]


def served_dirs(rest):
    """`python3 -m http.server`'s --directory values: -d DIR, -dDIR, and argparse's prefixes (--dir DIR, --d=DIR)."""
    out = []
    for k, a in enumerate(rest):
        opt, eq, val = a.partition("=")
        if opt == "-d" or (len(opt) >= 3 and "--directory".startswith(opt)):
            out.append(val if eq else (rest[k + 1 : k + 2] or [""])[0])
        elif a.startswith("-d") and len(a) > 2:
            out.append(a[2:])
    return out


def check_profile(name, rest, outs, ins, cwds, skip=()):
    """R3: only echo/printf/test name a path in a profile folder or run there; no folder walker (tar, cp -r, grep -r,
    git, ...) starts in or above the data folder in HOME. skip: the --profile values check_pw allowed."""
    if name in PRINTERS:
        return (
            PROFILE_REASON
            if any(map(guard_paths.in_profile, cwds))
            or any(map(guard_paths.in_profile, guard_paths.paths(outs + ins, cwds)))
            else None
        )
    args = [a for a in rest if a not in skip and a.split("=", 1)[-1] not in skip]
    grep_rec = False
    if name in GREP_TOOLS:
        has_pat, pos, pat_files, grep_rec, _ = grep_parse(args)
        if pos and not has_pat and not guard_paths.GLOB_RE.search(pos[0]):
            args.remove(pos.pop(0))  # `grep -n "<profile path>" README.md`: a pattern, not a file
        # a glob there may be several words to the shell, the others files: path_hits gives its matches
        args = args + pat_files
    else:
        pos = [a for a in args if not a.startswith("-")]
    udirs = unpack_dirs(name, rest)
    flags = RECURSIVE.get(name)
    walks = (
        (name in TREE_READERS and udirs is None)
        or grep_rec
        or (name == "find" and bool(FIND_ACTIONS & set(rest)))
        or (
            flags
            and any(
                re.match(rf"-[a-zA-Z]*[{flags}]", a)
                or any(_long_is(a, full, n) for full, n in _RECURSIVE_LONG.get(name, ()))
                for a in rest
            )
        )
    )
    serves = (
        re.fullmatch(r"python[\d.]*", name)
        and any(  # python3 -m http.server: its folder, to the network
            a == "-mhttp.server" or (a == "http.server" and rest[k - 1 : k] == ["-m"]) for k, a in enumerate(rest)
        )
    )
    walks = walks or serves
    dest = name in ("cp", "scp", "rsync", "ln") and not _target_dirs(rest)
    srcs = (
        [".", *served_dirs(rest)]
        if serves
        else args
        if name in ("git", "tar")
        else pos[1:]
        if name == "zip"
        else pos[:-1]
        if dest
        else pos
    ) or ["."]
    src_cwds = (
        cwds | {guard_paths.real(d, c) for d in tar_dirs(rest) for c in cwds} if name in ("tar", "bsdtar") else cwds
    )  # `-C ~ .local`
    if (
        any(map(guard_paths.in_profile, cwds))
        or any(map(guard_paths.in_profile, guard_paths.paths(args + (udirs or []) + outs + ins, cwds)))
        or (walks and any(map(guard_paths.in_area, guard_paths.paths(srcs, src_cwds))))
    ):  # `tar c ~/.local/share/qa-sdet`, `grep -r x ~/.local`
        return PROFILE_REASON


_NAME_PRINTERS = {"basename", "dirname", "echo", "printf", "ls"}  # run by xargs, they open no file


def xargs_opens(name, wrappers):
    """Whether xargs runs a program that opens the files whose names it reads from stdin (not one that only prints or
    lists them): no word of the call names those files, the command before it does (`find ~/.local | xargs cat`)."""
    return "xargs" in wrappers and name not in _NAME_PRINTERS


_COPY_VAL_OPTS = set(
    "-S --suffix -t --target-directory -m --mode -o --owner -g --group -Z --context "
    "--backup-dir --compare-dest --copy-dest --link-dest -e --rsh --exclude --include --filter "
    "--chmod --chown --bwlimit --log-file".split()
)


def pos_args(rest, val_opts):
    """Positional arguments of a command, skipping values of val_opts and honoring `--`."""
    out, skip, end = [], False, False
    for a in rest:
        if end:
            out.append(a)
        elif skip:
            skip = False
        elif a == "--":
            end = True
        elif a.startswith("-"):
            skip = a in val_opts
        else:
            out.append(a)
    return out


SED_WRITES = re.compile(r"(?:^|[\s;{}/!$\d])[wWe]\s*\S|/[gpiImM\d]*[we]\b")  # w/W/e commands, s///w and s///e
# print > file (a `>` anywhere after a print: a string can hold `;` or `}`, and a comma goes on to the next line),
# a command run, a pipe
AWK_WRITES = re.compile(r"\bprintf?\b[^>]*>|\bsystem\s*\(|\|")


def filter_writes(name, rest):
    """Files a text filter writes besides stdout: sort/shuf -o, uniq's second operand, split's prefix, csplit -f; for a
    sed or awk program that can write a file or run a command, every word it names, its input files too (FILENAME)."""
    if name in ("sort", "shuf"):
        return guard_shell.opt_values(rest, "--output") + [
            m.group(1) or (rest[k + 1 : k + 2] or [""])[0]
            for k, a in enumerate(rest)
            if (m := re.fullmatch(r"-[a-zA-Z]*o(.*)", a, re.S))
        ]
    if name == "uniq":
        return pos_args(rest, {"-f", "-s", "-w", "--skip-fields", "--skip-chars", "--check-chars"})[1:2]
    if name == "split":
        vals = {"-a", "-b", "-C", "-l", "-n", "-t", "--bytes", "--line-bytes", "--lines", "--number", "--separator"}
        return pos_args(rest, vals | {"--suffix-length", "--additional-suffix", "--filter"})[1:2]
    if name == "csplit":
        return guard_shell.opt_values(rest, "-f", "--prefix") + [a[2:] for a in rest if re.fullmatch(r"-f.+", a, re.S)]
    words = [guard_shell.unmark(a) for a in rest]  # a quoted `>` is marked: here it is the program's own redirection
    if re.fullmatch(r"g?sed", name):  # its script: the -e values, else the first operand (the rest are files)
        prog = SED_WRITES
        code = (
            guard_shell.opt_values(words, "-e", "--expression")
            or pos_args(words, {"-f", "--file", "-l", "--line-length"})[:1]
        )
    elif re.fullmatch(r"[gmn]?awk", name):
        prog, code = AWK_WRITES, pos_args(words, {"-F", "-v", "-f", "-W", "--file", "--assign"})[:1]
    else:
        return []
    if any(prog.search(c) for c in code):
        return [w.strip("\"'{}();") for a in words for w in (a, *re.split(r"[\s>|]+", a))]
    return []


# every option openssl's help types an outfile (OpenSSL 4.1); `-out=x` and `--out x` are read too
OPENSSL_OUTS = "-out -keyout -writerand -msgfile -keylogfile -sess_out -secret -outpubkey -certsout".split()
XXD_VALUED = re.compile(r"--?(?:c(?:ols.*)?|g(?:roup.*)?|l(?:en.*)?|n(?:ame.*)?|s(?:eek.*)?|o|R)")  # take the next word
TAR_VALUED = "bCfFgHIKLNTVX"  # GNU tar's short options that take a value
_TAR_MODE_RE = re.compile(rf"-[^-{TAR_VALUED}]*[cruA]")  # -czvf: creates, appends to or updates its archive
_TAR_MODES = ("--create", "--append", "--update", "--catenate", "--concatenate", "--delete")
# zip 3.0's options that take a value: a letter the rest of its word or the next one (-b/tmp, -rb /tmp), -tt, -lf,
# -TT and -UN the next word; -db and -ws are flags
ZIP_VALUED, ZIP_VALUED2, ZIP_FLAGS2 = "bnOPZst", {"tt", "lf", "TT", "UN"}, {"db", "ws"}
ZIP_LONG_VALUED = (
    "--temp-path --suffixes --from-date --before-date --output-file --password --compression-method --split-size "
    "--dot-size --logfile-path --unzip-command --unicode".split()
)
LZ4_NO_OUTPUT = {"--stdout", "--to-stdout", "--multiple", "--test", "--list"}
PATCH_VALUED = "BDFYdgiopVrz"  # GNU patch's short options that take a value
GIT_CONFIG_VALUED = ("--file", "--blob", "--type", "--default", "--comment", "--value", "--url")
GIT_CONFIG_WRITES = "--add --unset --unset-all --replace-all --rename-section --remove-section --edit".split()


def short_values(rest, valued, want):
    """The values of the short options in `want`, as getopt reads a cluster: its first letter in `valued` takes the rest
    of the word, else the next word (`-cvf a.tar`, `-cfa.tar`, `-co out`)."""
    out, take = [], None  # take: the next word is a value, kept when True
    for a in takewhile(lambda x: x != "--", rest):
        if take is not None:
            out += [a] if take else []
            take = None
        elif re.match(r"-[^-]", a):
            k, c = next(((k, c) for k, c in enumerate(a[1:], 2) if c in valued), (0, ""))
            if c and a[k:]:
                out += [a[k:]] if c in want else []
            elif c:
                take = c in want
    return out


def long_values(rest, full, n):
    """The values of a GNU long option, given by any prefix of n or more letters: `--out x`, `--output=x`."""
    return [
        a.split("=", 1)[1] if "=" in a else (rest[k + 1 : k + 2] or [""])[0]
        for k, a in enumerate(rest)
        if _long_is(a.split("=", 1)[0], full, n)
    ]


def xxd_writes(rest):
    """xxd [options] [infile [outfile]]: its options end at the first other word, and the words after the infile are
    the file it writes (a hex dump, or with -r the bytes)."""
    k = 0
    while k < len(rest) and rest[k] != "--" and re.match(r"-.", rest[k]):  # `-` alone is stdin
        k += 2 if XXD_VALUED.fullmatch(rest[k]) else 1
    pos = rest[k + 1 :] if rest[k : k + 1] == ["--"] else rest[k:]
    return pos[1:]


def tar_archives(rest):
    """The archive tar writes when it creates, appends to, updates or deletes from one: -f / --file, or an old-style
    `cf a.tar`, and the snapshot file -g / --listed-incremental names; read from the folder it runs in and from each
    -C folder."""
    old = rest[0] if rest and not rest[0].startswith("-") else ""  # its first word, when no dash starts it
    if not (
        set(old) & set("cruA")
        or any(_TAR_MODE_RE.match(a) or any(_long_is(a.split("=", 1)[0], m, 4) for m in _TAR_MODES) for a in rest)
    ):
        return []
    values = iter(rest[1:])  # old-style letters that take a value take the next words, in order
    files = [v for c in old if c in TAR_VALUED and (v := next(values, None)) is not None and c in "fg"]
    files += short_values(rest, TAR_VALUED, "fg") + guard_shell.opt_values(rest, "--file")
    files += long_values(rest, "--listed-incremental", 7)  # --li and --lis are --list's too
    return files + [os.path.join(d, f) for d in tar_dirs(rest) for f in files]


def zip_writes(rest):
    """zip [options] archive [files]: the archive, or the --out file it writes instead (none when -sf only lists it),
    and the -lf log file. A -i / -x list takes every word up to the next option."""
    outs, logs, pos, take, listing = [], [], [], "", False  # take: the option the next word is the value of

    def keep(opt, val):  # an option's value: the file it writes, for -O and -lf
        if opt in ("O", "--output-file", "lf", "--logfile-path"):
            (outs if opt in ("O", "--output-file") else logs).append(val)

    for a in rest:
        if take:
            keep(take, a)
            take = ""
        elif a == "-" or not a.startswith("-"):
            pos += [] if listing else [a]
        elif a.startswith("--"):
            name, eq, val = a.partition("=")
            full = next((f for f in ZIP_LONG_VALUED if _long_is(name, f, 5)), "")
            if eq:
                keep(full, val)
            take = "" if eq else full
            listing = _long_is(name, "--include", 5) or _long_is(name, "--exclude", 5)
        else:
            listing = a in ("-i", "-x")
            if a[1:] in ZIP_VALUED2:
                take = a[1:]
            elif a[1:] not in ZIP_FLAGS2 and (k := next((k for k, c in enumerate(a[1:], 2) if c in ZIP_VALUED), 0)):
                if a[k:]:
                    keep(a[k - 1], a[k:])
                take = "" if a[k:] else a[k - 1]
    listed = "-sf" in rest or any(_long_is(a, "--show-files", 7) for a in rest)
    return logs + ([] if listed else outs or pos[:1])


def sevenzip_writes(rest):
    """7z <command> <archive> [files]: the archive a, u, d and rn write. Its switches glue their values (-tzip)."""
    end = rest.index("--") if "--" in rest else len(rest)
    words = [a for a in rest[:end] if not a.startswith("-")] + rest[end + 1 :]
    return words[1:2] if words[:1] and words[0].lower() in ("a", "u", "d", "rn") else []


def git_config_writes(args):
    """The file `git config -f <file>` writes: when it sets, adds, unsets, renames, removes or edits (a subcommand, an
    option, or a key and a value), not when it gets or lists."""
    files = short_values(args, "f", "f") + long_values(args, "--file", 5)
    pos = pos_args(args, {"-f", *GIT_CONFIG_VALUED})
    opts = [a.split("=", 1)[0] for a in args if a.startswith("--")]
    reads = any(o.startswith("--get") or _long_is(o, "--list", 4) for o in opts) or "-l" in args
    return (
        files
        if "-e" in args
        or any(_long_is(o, w, 4) for o in opts for w in GIT_CONFIG_WRITES)
        or pos[:1] in (["set"], ["unset"], ["rename-section"], ["remove-section"], ["edit"])
        or (len(pos) > 1 and not reads and pos[0] not in ("get", "list"))
        else []
    )


def git_bundle_writes(args):
    """The file `git bundle create [options] <file> <revs>` writes (`-` is stdout)."""
    words = iter(args[1:] if args[:1] == ["create"] else [])
    for a in words:
        if a == "--version":
            next(words, None)
        elif a == "-" or not a.startswith("-"):
            return [a] if a != "-" else []
    return []


def patch_dirs(rest):
    """The folders patch writes the files its diff names in: its -d / --directory folder (else the one it runs in), and
    the folder of its -B / --prefix backups."""
    dirs = short_values(rest, PATCH_VALUED, "d") + long_values(rest, "--directory", 4)
    backups = short_values(rest, PATCH_VALUED, "B") + long_values(rest, "--prefix", 4)
    return (dirs or ["."]) + [os.path.dirname(b) or "." for b in backups]


def git_command(rest):
    """git's subcommand, its words, and the -C folders before it: `git -C <dir> -c k=v clean ...`."""
    k, dirs = 0, []
    while k < len(rest) and rest[k].startswith("-"):
        dirs += rest[k + 1 : k + 2] if rest[k] == "-C" else []
        k += 2 if rest[k] in ("-C", "-c", "--git-dir", "--work-tree") else 1
    return (rest[k], rest[k + 1 :], dirs) if k < len(rest) else ("", [], dirs)


def squeezer_writes(name, rest):
    """The file a (de)compressor or gpg writes by name: zstd -o and each input's name in its --output-dir-flat|-mirror
    folder, lz4's output operand, brotli -o/--output, gpg -o/--output."""
    if re.fullmatch(r"(un)?zstd(mt)?", name):
        dirs = long_values(rest, "--output-dir-flat", 17) + long_values(rest, "--output-dir-mirror", 19)
        ins = pos_args(rest, {"-o", "-D", "--output-dir-flat", "--output-dir-mirror"})
        names = {n for i in ins for n in (SQUEEZED.sub("", i), i + ".zst")}
        dirs_names = [os.path.join(d, n) for d in dirs for i in names for n in {os.path.basename(i), i.lstrip("/")}]
        return short_values(rest, "oD", "o") + dirs_names
    if re.fullmatch(r"(un)?lz4c?", name):  # lz4 [arg] [input] [output], unless to stdout, testing or several inputs
        opts = [a for a in takewhile(lambda a: a != "--", rest) if a.startswith("-")]
        if any(o in LZ4_NO_OUTPUT or re.fullmatch(r"-[a-zA-Z\d]*[cmt][a-zA-Z\d]*", o) for o in opts):
            return []
        return pos_args(rest, {"-D"})[1:2]
    if name == "brotli":
        return short_values(rest, "oqwSD", "o") + long_values(rest, "--output", 5)
    if re.fullmatch(r"gpg2?", name):
        return short_values(rest, "o", "o") + long_values(rest, "--output", 5)
    return []


def named_writes(name, rest):
    """Files a program writes because a word names them: xxd's outfile, iconv -o, openssl's output files, the archive
    tar c/r/u, zip and 7z a/u/d/rn write, zip's -lf log, tar -g's snapshot, git's --output (git archive -o too), the
    file git config -f changes and the one git bundle create makes (git's from each -C folder), find's -fprint files and
    the output file of python -m json.tool, the archive python -m zipfile|tarfile -c makes, the output of zstd, lz4,
    brotli and gpg."""
    if squeezed := squeezer_writes(name, rest):
        return squeezed
    if name == "xxd":
        return xxd_writes(rest)
    if name == "iconv":
        return short_values(rest, "fto", "o") + long_values(rest, "--output", 3)
    if name == "openssl":
        return guard_shell.opt_values(rest, *OPENSSL_OUTS, *("-" + o for o in OPENSSL_OUTS))
    if name in ("tar", "bsdtar"):
        return tar_archives(rest)
    if name == "zip":
        return zip_writes(rest)
    if name in ("7z", "7za", "7zr", "7zz"):
        return sevenzip_writes(rest)
    if name == "cpio":  # copy-out writes its -F / -O archive
        files = short_values(rest, CPIO_VALUED, "FO") + long_values(rest, "--file", 4)
        return files if cpio_mode(rest) == "o" else []
    if name == "ar":  # r, q, d, m and s rewrite the archive: the word after the key, past a/b/i's member and N's count
        key, words = ar_words(rest)
        if not set(key) & set("rqdms") or set(key) & set("xtp"):
            return []
        return words[bool(set(key) & set("abi")) + ("N" in key) :][:1]
    if name == "patch":  # -o / --output, -r / --reject-file
        return (
            short_values(rest, PATCH_VALUED, "or")
            + long_values(rest, "--output", 3)
            + long_values(rest, "--reject-file", 11)
        )
    if name == "find":  # -fprint FILE, -fprint0 FILE, -fls FILE and -fprintf FILE FORMAT write FILE
        return guard_shell.opt_values(rest, "-fprint", "-fprint0", "-fls", "-fprintf")
    if (made := _py_archive(name, rest, "c")) is not None:  # python -m zipfile|tarfile -c <archive> <files>
        return made[:1]
    if py := py_module(name, rest):  # json.tool IN OUT writes OUT
        return pos_args(py[1], {"--indent"})[1:2] if py[0] == "json.tool" else []
    if name != "git":
        return []
    sub, args, dirs = git_command(rest)
    args = list(takewhile(lambda a: a != "--", args))
    outs = guard_shell.opt_values(args, "--output") + (short_values(args, "o", "o") if sub == "archive" else [])
    outs += git_config_writes(args) if sub == "config" else git_bundle_writes(args) if sub == "bundle" else []
    return outs + [os.path.join(d, o) for d in dirs for o in outs]


def changes(name, rest, outs, cwds, root):
    """R5/R4: does it change root (the data folder, a config file) or remove a folder above it? Reads and copies don't."""

    def hit(w, up=False):
        return any(
            guard_paths.under(p, root) or (up and guard_paths.ancestor(p, root)) or guard_paths.same_file(p, root)
            for c in cwds
            for p in guard_paths.path_hits(w, c)
        )

    opts, pos = [a for a in rest if a.startswith("-")], [a for a in rest if not a.startswith("-")]
    if any(hit(o) for o in outs) or any(hit(w) for w in filter_writes(name, rest) + named_writes(name, rest) if w):
        return True
    if name in guard_tools.HTTP_CLIENTS and any(hit(w) for w in http_writes(rest, cwds)):
        return True
    h = guard_paths.home() + os.sep

    def lands(d):  # files unpacked in d reach root: into it, over it, or above it short of HOME (`tar x -C ~/.local`:
        return (  # its members' paths, share/qa-sdet/app.db)
            hit(d)
            or hit(os.path.join(d, os.path.basename(root)))
            or any(guard_paths.ancestor(p, root) and p.startswith(h) for c in cwds for p in guard_paths.path_hits(d, c))
        )

    if name == "patch" and any(map(lands, patch_dirs(rest))):  # the files its diff names, there
        return True
    if (dirs := unpack_dirs(name, rest)) is not None:
        return any(map(lands, dirs))
    if name == "find":  # `find ~ -name '*.pyc' -delete` is fine, `find ~ -name '*.db' -delete` isn't
        names = {os.path.basename(root)} | (set(os.listdir(root)) if os.path.isdir(root) else set())
        pats = [(a, guard_paths.bash_glob(rest[k + 1])) for k, a in enumerate(rest[:-1]) if a in ("-name", "-iname")]
        up = not pats or any(
            fnmatch(f.lower(), p.lower()) if o == "-iname" else fnmatch(f, p) for o, p in pats for f in names
        )
        k = 0
        while k < len(rest) and (rest[k] in ("-H", "-L", "-P", "-D", "--") or re.fullmatch(r"-O\d*", rest[k])):
            k += 2 if rest[k] == "-D" else 1
        return bool(FIND_ACTIONS & set(rest)) and any(
            hit(a, up) for a in list(takewhile(lambda a: a[:1] not in "-(!", rest[k:])) or ["."]
        )
    if name in SQUEEZERS:  # replace each file with its (un)packed copy, unless kept or sent to stdout
        keep = any(
            o in ("--stdout", "--to-stdout", "--keep", "--test", "--list") or re.fullmatch(r"-[a-zA-Z\d]*[cktl]\w*", o)
            for o in opts
        ) or (name in ("zstd", "unzstd", "lz4", "unlz4") and "--rm" not in opts)
        return not keep and any(hit(w, True) for a in pos for w in {a, SQUEEZED.sub("", a)})
    if name == "zip" and any(o == "--move" or re.fullmatch(r"-[a-zA-Z\d]*m\w*", o) for o in opts):
        return any(hit(a, True) for a in pos[1:])  # zip -m deletes what it packed
    if name in ("tar", "bsdtar") and any(_long_is(o, "--remove-files", 5) for o in opts):
        dirs = cwds | {guard_paths.real(d, c) for d in tar_dirs(rest) for c in cwds}
        return any(
            guard_paths.ancestor(p, root) or guard_paths.under(p, root)
            for d in dirs
            for a in pos
            for p in guard_paths.path_hits(a, d)
        )
    if name == "git" and (sub := git_removes(rest)) is not None:
        return any(hit(a, True) for a in sub)
    tdir = _target_dirs(rest)
    cpos = pos_args(rest, _COPY_VAL_OPTS) if name in WRITERS | {"mv"} else pos
    srcs, dests = (cpos, tdir) if tdir else (cpos[:-1], cpos[-1:])
    spill = (  # the copy lands in the folder itself: `cp -r a/. d`, `cp -rT a d`, `rsync -a a/ d`
        any(re.fullmatch(r"-[a-zA-Z]*T", o) or _long_is(o, "--no-target-directory", 6) for o in opts if name != "rsync")
        or any(re.search(r"(^|/)\.?$", s.rstrip("/") or "/") or (name == "rsync" and s.endswith("/")) for s in srcs)
    )
    dests += [  # ... or becomes it, when it isn't there yet (`cp -r a .playwright`)
        os.path.join(t, os.path.basename(root))
        for t in dests
        if name in WRITERS | {"mv"} and (spill or not any(os.path.lexists(guard_paths.real(t, c)) for c in cwds))
    ]
    dests += [os.path.join(t, os.path.basename(s.rstrip("/"))) for t in dests for s in srcs]  # `mv x <folder>/`
    moves = name == "mv" or (name == "rsync" and any(a.startswith("--remove-source") for a in rest))
    mirror = name == "rsync" and any(a.startswith("--delete") for a in rest)  # deletes what the source lacks
    rec = name != "rm" or any(re.match(r"-[a-zA-Z]*[rR]", o) or _long_is(o, "--recursive", 5) for o in opts)
    return (
        (
            name in WRITERS | {"mv"}
            and (
                any(hit(t, mirror) for t in (pos if name == "tee" else dests))
                or (moves and any(hit(s, True) for s in srcs))
            )
        )
        or (
            name in REMOVERS - {"mv"}
            and any(hit(a, rec) for a in ([a[3:] for a in pos if a.startswith("of=")] if name == "dd" else pos))
        )
        or (name in EDITORS and any(hit(a, name == "rename") for a in pos))
        or (
            name in INPLACE
            and any(
                re.match(r"-[a-zA-Z]*i", o) or o.startswith("--in-place") or ("awk" in name and o.startswith("--incl"))
                for o in opts
            )
            and any(hit(a) for a in pos)
        )  # sed -i / perl -pi rewrite the file in place
        or (name == "sqlite3" and not sqlite_readonly(rest) and any(hit(a) for a in pos))
    )


# sqlite3's options that take the next word (-pagecache and -lookaside two), with one dash or two
SQLITE_VALUED = set(
    "cmd init separator nullvalue newline vfs mmap heap maxsize escape nonce threadsafe sorterref".split()
)


def sqlite_readonly(rest):
    """Whether sqlite3 opens its DB read-only: -readonly (or --readonly) as an option, not as the value of another
    (`-cmd -readonly` runs a command named so, and the DB opens for writing)."""
    k = 0
    while k < len(rest) and rest[k] != "--":
        opt = rest[k].lstrip("-") if re.match(r"--?[a-z]", rest[k]) else None
        if opt == "readonly":
            return True
        k += 1 + (2 if opt in ("pagecache", "lookaside") else opt in SQLITE_VALUED)
    return False


def git_removes(rest):
    """The pathspecs a `git clean -x/-X` or `git stash --all` removes ignored files under (qa-out/ is ignored), else None."""
    sub, args, _ = git_command(rest)
    opts, pos = [a for a in args if a.startswith("-")], [a for a in args if not a.startswith("-")]
    if sub == "clean":
        dry = any(o == "--dry-run" or re.fullmatch(r"-[a-zA-Z]*n[a-zA-Z]*", o) for o in opts)
        ignored = any(re.fullmatch(r"-[a-zA-Z]*[xX][a-zA-Z]*", o) for o in opts)
        return (pos or ["."]) if ignored and not dry else None
    if sub == "stash" and any(o in ("-a", "--all") for o in opts):
        return [a for a in pos if a not in ("push", "save")] or ["."]
    return None


# curl 8.3+: -w '%output{file}…' writes the rest to file, '%output{>>file}' appends (a quoted `>` reads as QUOTED_GT)
CURL_OUTPUT_RE = re.compile(rf"%output\{{[>{guard_shell.QUOTED_GT}]{{0,2}}([^}}]*)\}}")


def http_writes(rest, cwds):
    """Paths an HTTP client may write: any argument (also after `=`, or glued to a short option: -o<file>, -so <file>),
    the file of a curl -w `%output{file}`, and each URL's file name in the cwd or a folder argument (curl -O, wget,
    aria2c save under the remote name)."""
    words = [
        w
        for a in rest
        for w in {
            a,
            a.split("=", 1)[-1],
            *(a[k:] for k in range(2, len(a)) if re.match(r"-[^-]", a)),
            *CURL_OUTPUT_RE.findall(a),
        }
        if w
    ]
    names = {os.path.basename(re.split(r"[?#]", w)[0]) for w in words} - {""}  # every name: -o x under --output-dir
    dirs = set(cwds) | {p for w in words for c in cwds if os.path.isdir(p := guard_paths.real(w, c))}
    dirs |= {guard_paths.real(d, c) for d in guard_shell.opt_values(rest, "--output-dir") for c in cwds}
    return words + [os.path.join(d, n) for d in dirs for n in names]


def marker_files(cwds):
    """R6: the run marker the explorer runs under, as read_marker finds it (the home of the cwd or the project,
    <home>/.active), the hook's count of its calls beside it (the spin and failure nudges read it), and the home's
    record of its project (.project: the qa-rules.md a home run's brief takes)."""
    bases = {b for b in (*cwds, os.environ.get("CLAUDE_PROJECT_DIR")) if b}
    names = (".active", ".active.progress", ".project")
    return {os.path.join(guard_paths.home_of(b), n) for b in bases for n in names}


MODE_CHANGERS = {"chmod", "chown", "chgrp", "chattr", "setfacl"}


def changes_mode(name, rest, cwds, root):
    """Does it change the mode, owner or attributes of root or of a folder above it? `chmod 000` on the progress file
    leaves the hooks unable to count a call (no spin or failure nudge, no trace), on the marker unable to read the run."""
    return name in MODE_CHANGERS and any(
        guard_paths.under(p, root) or guard_paths.ancestor(p, root)
        for a in rest
        if not a.startswith("-")
        for c in cwds
        for p in guard_paths.path_hits(a, c)
    )


RUN_FILE_REASON = (
    "the explorer's run file .data/run-<slug>.json is written by qa-mem case, record and finish, its brief "
    ".data/brief-<slug>.md and the earlier attempt's copy .data/prior-<slug>.json by dispatch and the run's "
    ".data/plan.json by the plan: no command of the explorer's writes, moves, removes or touches any of them"
)
TOUCH_VALUED = {"-r", "-d", "-t", "--reference", "--date"}
# prior-<slug>.json: the run file dispatch saved, merged back into run-<slug>.json when the explorer stops
RUN_FILE_NAMES = {"run-*.json", "brief-*.md", "prior-*.json", "plan.json"}
RUN_FILE_NAME_RE = re.compile(r"(?:run|prior)-[^/\s'\"=;|&<>]+\.json|brief-[^/\s'\"=;|&<>]+\.md|plan\.json")


def run_files(cwds, marker, words=()):
    """R4: the run files, briefs and plans of the runs in qa-out and <home>/runs (of a folder the call may run in or the
    project, or the one a folder is in), <run>/.data/run-*.json, brief-*.md, prior-*.json and plan.json, and the
    marker's own three before they exist; also each such name the command's words give, in every one of those .data
    folders: a run file or brief of a page not run yet, a plan.json, are made by `cp x <run>/.data/` as well. Found in
    review: a touched brief makes the run file look like an earlier attempt's, and the next `qa-mem case` restarts it.
    Found in audit: a prior copy is merged back into the run file, so writing one wrote the run file."""
    homes = {b for b in (*cwds, os.environ.get("CLAUDE_PROJECT_DIR")) if b}
    roots = guard_paths.run_roots(homes) | {
        os.sep.join(parts[: parts.index("qa-out") + 1])
        for b in homes
        if "qa-out" in (parts := os.path.realpath(b).split(os.sep))
    }
    # not a vulnerability (S2083): the guard lists the files it protects
    datas = {
        os.path.realpath(d) for r in roots for d in glob.glob(os.path.join(glob.escape(r), "*", ".data"))
    }  # NOSONAR
    found = {
        os.path.realpath(f)
        for d in datas
        for pat in RUN_FILE_NAMES
        for f in glob.glob(os.path.join(glob.escape(d), pat))  # NOSONAR
    }
    m = marker or {}
    if m.get("run_dir") and m.get("slug"):
        data = os.path.join(str(m["run_dir"]), ".data")
        datas.add(os.path.realpath(data))
        found |= {
            guard_paths.real(f"{k}-{m['slug']}{x}", data)
            for k, x in (("run", ".json"), ("brief", ".md"), ("prior", ".json"))
        }
    named = {n for w in words for n in RUN_FILE_NAME_RE.findall(w)}
    return found | {os.path.join(d, n) for d in datas for n in named}


def changes_run_file(name, rest, outs, cwds, files):
    """Does the explorer's command write, move, remove or touch one of files (run_files)? Reads and copies of it don't."""
    if name == "touch":
        return any(p in files for a in pos_args(rest, TOUCH_VALUED) for c in cwds for p in guard_paths.path_hits(a, c))
    return any(changes(name, rest, outs, cwds, f) for f in files)


def config_files(cwds):
    """R4: the qa-sdet config (allowedHosts) and the playwright-cli config files that would pick its browser: the one
    in HOME, and the one of each folder given and of the project, where qa-mem browser-open starts it (found in an
    audit: `cd qa-out/r && cp x ../../.playwright/cli.config.json` passed)."""
    bases = {b for b in (*cwds, os.environ.get("CLAUDE_PROJECT_DIR")) if b}
    return {os.path.realpath(guard_paths.CONFIG), guard_paths.real("~/.playwright/cli.config.json", "/")} | {
        guard_paths.real(".playwright/cli.config.json", c) for c in bases
    }


_GREP_VAL_OPTS = set(
    "-e --regexp -f --file -m --max-count -A -B -C --after-context --before-context --context "
    "--include --exclude --exclude-dir --label --binary-files --devices --directories "
    "--color --colour -d -D".split()
)
