"""Read and seal existing audio assets for Ufor sample instruments."""

import struct
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import BinaryIO

import soundfile
from reccy.runtime.asset_sets import stream_identity
from reccy.runtime.assets import (
    AssetStore,
    ObjectIdentity,
    SourceKind,
    source_fingerprint,
)
from ufor.samples.metadata import AudioMetadata, EmbeddedLoop

from .model import MultipleLoops


def read_audio_metadata(path: Path) -> AudioMetadata:
    """Read decoded layout plus embedded loop metadata when supported."""
    with snapshot(path.parent, path) as (stream, identity):
        return inspect_audio(stream, str(path), identity=identity)


@contextmanager
def open_sample(path: Path) -> Generator[BinaryIO]:
    """Snapshot a local sample once, bounded by its observed file length."""
    with snapshot(path.parent, path) as (stream, _):
        yield stream


@contextmanager
def snapshot(root: Path, path: Path) -> Generator[tuple[BinaryIO, ObjectIdentity]]:
    """Open a verified copy through the authorized root, keeping subpaths confined."""
    with TemporaryDirectory(prefix='safaz-sample-') as directory:
        store = AssetStore(Path(directory), credential_scope='local')
        entry = store.import_file(
            root,
            path.relative_to(root).as_posix(),
            maximum_bytes=max(1, path.stat().st_size),
            source_key=source_fingerprint({'path': str(path)}, {}, None, {}),
            source_kind=SourceKind.local_file,
        )
        with store.open_entry(entry.id) as stream:
            yield stream, entry.object


def inspect_audio(
    stream: BinaryIO, label: str, *, identity: ObjectIdentity | None = None
) -> AudioMetadata:
    """Inspect decoded facts and loop metadata from the same verified snapshot."""
    if identity is None:
        identity = stream_identity(stream)
    try:
        info = soundfile.info(stream)
    except soundfile.LibsndfileError as e:
        raise ValueError(f'Cannot read SFZ sample {label}: {e}') from e

    stream.seek(0)
    loop = None
    loop_known = False
    if info.format in ('WAV', 'WAVEX'):
        loop = _wav_loop(stream, label, identity.length)
        loop_known = True
    elif info.format == 'FLAC' and stream.read(4) == b'fLaC':
        loop = _flac_loop(stream, label, identity.length)
        loop_known = True

    return AudioMetadata(
        sample_rate=info.samplerate,
        encoding=f'{info.format}/{info.subtype}',
        byte_length=identity.length,
        sha256=identity.sha256,
        channels=info.channels,
        frames=info.frames,
        embedded_loop=loop,
        embedded_loop_known=loop_known,
    )


def _wav_loop(fp: BinaryIO, label: str, file_size: int) -> EmbeddedLoop | None:
    if fp.read(4) not in (b'RIFF', b'RF64'):
        return None
    fp.seek(4, 1)
    if fp.read(4) != b'WAVE':
        return None
    while header := fp.read(8):
        if len(header) != 8:
            raise ValueError(f'Truncated WAV chunk header in {label}')
        name, size = struct.unpack('<4sI', header)
        if name == b'smpl':
            if size > file_size - fp.tell():
                raise ValueError(f'Truncated WAV smpl chunk in {label}')
            return _read_smpl_chunk(label, fp, size)
        if name == b'data' and size == 0xFFFFFFFF:
            return None
        fp.seek(size + size % 2, 1)
    return None


def _flac_loop(fp: BinaryIO, label: str, file_size: int) -> EmbeddedLoop | None:
    while True:
        header = fp.read(4)
        if len(header) != 4:
            raise ValueError(f'Truncated FLAC metadata block header in {label}')
        size = int.from_bytes(header[1:], 'big')
        block_end = fp.tell() + size
        if block_end > file_size:
            raise ValueError(f'Truncated FLAC metadata block in {label}')
        # FLAC foreign metadata stores one RIFF chunk per riff APPLICATION block.
        if (header[0] & 0x7F) == 2 and size >= 8 and fp.read(8) == b'riffsmpl':
            if size < 12:
                raise ValueError(f'Truncated FLAC RIFF smpl chunk in {label}')
            chunk_size = int.from_bytes(fp.read(4), 'little')
            if chunk_size > size - 12:
                raise ValueError(f'Truncated FLAC RIFF smpl chunk in {label}')
            return _read_smpl_chunk(label, fp, chunk_size)
        if header[0] & 0x80:
            return None
        fp.seek(block_end)


def _read_smpl_chunk(path: str, fp: BinaryIO, size: int) -> EmbeddedLoop | None:
    data = fp.read(min(size, 60))
    if len(data) < 36:
        raise ValueError(f'Truncated RIFF smpl chunk in {path}')
    loop_count = struct.unpack_from('<I', data, 28)[0]
    if not loop_count:
        return None
    if size < 36 + 24 * loop_count or len(data) < 60:
        raise ValueError(f'Truncated RIFF smpl loop in {path}')
    loop_type = struct.unpack_from('<I', data, 40)[0]
    start, inclusive_end = struct.unpack_from('<II', data, 44)
    if loop_count > 1:
        return MultipleLoops(
            start_frame=start,
            end_frame=inclusive_end + 1,
            loop_type=loop_type,
            count=loop_count,
        )
    return EmbeddedLoop(
        start_frame=start, end_frame=inclusive_end + 1, loop_type=loop_type
    )
