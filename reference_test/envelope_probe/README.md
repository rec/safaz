# Frozen sfizz envelope isolation

This diagnostic client links to the unmodified pinned sfizz envelope, LFO and
filter classes.
The normal reference assertions and `2/32768 + 2e-6` waveform limit remain intact.

Build the ordinary upstream renderer using the parent reference README, then
configure this separate client. `SFIZZ_SOURCE` must be an absolute path to the
clean checkout at `f5c6e29f23b8057867c08e88f5f6ac6738baa30b`, including submodules:

```sh
uv run --no-project --with cmake==3.31.10 cmake -S reference_test/envelope_probe -B .reference/probe-build -DSFIZZ_SOURCE=/ABSOLUTE/PATH/TO/sfizz -DCMAKE_BUILD_TYPE=Release -DCMAKE_CXX_STANDARD=17
uv run --no-project --with cmake==3.31.10 cmake --build .reference/probe-build --target envelope_probe --config Release --parallel 4
uv run --no-sync pytest -q reference_test/test_filter_envelope_isolation.py --require-reference --sfizz-source .reference/sfizz --sfizz-build .reference/build --sfizz-render .reference/build/library/bin/sfizz_render --sfizz-envelope-probe .reference/probe-build/envelope_probe --reference-output RESULTS
```

Use a fresh results directory. Windows executable locations can differ by
generator/configuration, as described in the parent README. The probe bypasses
asset acquisition, but the full player-resynthesis cases also use the installed
safaz/enge import path and are subject to its platform limitations.

The suite contains twelve import/runtime equation checks, 36 direct class probes
(twelve profiles at blocks 64/256/257), and seven full player-resynthesis cases.
The direct probes use a common, held 500 Hz square-wave source for two seconds at
48 kHz. Its gain is the declared client master gain and SFZ mono center law,
never a value fitted to recorded output. They exclude source loading, MIDI,
amplifier attenuation and LFOs from the filter comparisons. The `combined`
profile probes its 600-cent envelope component at the common base cutoff;
tracking and the known triangle/parabolic LFO convention are separate effects.

`isolated.wav` contains nine float channels, in this order:

1. Portable envelope level.
2. Frozen sfizz envelope level.
3. Independent TPT filter with portable levels.
4. Independent TPT filter with sfizz levels.
5. Frozen sfizz filter with portable levels.
6. Frozen sfizz filter with sfizz levels.
7. Frozen sfizz amplifier envelope level.
8. Frozen sfizz filter with sfizz levels and amplifier applied.
9. Portable amplifier envelope level.

These are diagnostic signals, including DC control values. `amplifier.wav`
separately contains three channels: the portable amplifier law, the actual
sfizz amplifier, and the source-defined prediction that advances the same law
by one sample before output. Each is applied before the same TPT filter and
portable cutoff trajectory. The prediction does not change native timing or
the original acceptance comparison. Reports measure each factor
independently; their maximum errors are not additive. Constant-cutoff controls
check that the filter difference disappears when modulation is removed.
The imported filter and amplifier envelopes are also observed at 2,000 evenly
spaced rational times, plus the gate if not already included, and compared with
their independent declared equations.

Full player resynthesis uses the source-audited clock increment and strict event
comparison in `sfizz_render.cpp` / `fmidi_mini.cpp`, plus the single repeated
source sample in `Voice::renderBlock` / `fillWithData`. It feeds that declared
source timeline into the actual frozen sfizz envelope/filter classes. No event
offset, gain or curve is searched for or fitted to the WAV. `resynthesis.json`
retains both this explanatory prediction's comparison and the original failing
native/reference measurement. A truncated reference remains a failed prediction;
it is not retried, xfailed or silently replaced.

Run `reference_test/test_filter_lfo_residual.py` with the same options to
isolate the oscillator and dynamic low-pass response on the first 8,192 source
frames. Its `lfo-trace.txt` columns contain the frozen oscillator level, frozen
filter output driven by the authored parabolic levels, and frozen filter output
driven by its own oscillator. `isolated-lfo.json` reports each contribution and
compares the combined prediction with the renderer using the existing limit.

For comparison with retained normal evidence, first verify `instrument.sfz`,
`a.wav` and `performance.mid` byte-for-byte with `cmp`. A decoded diagnostic
difference can be inspected without converting it to integer samples:

```sh
ffmpeg -i PREDICTION.wav -i RETAINED_REFERENCE.wav -filter_complex '[0:a]aformat=sample_fmts=dblp[a];[1:a]aformat=sample_fmts=dblp[b];[a][b]amerge=inputs=2,pan=stereo|c0=c0-c2|c1=c1-c3,aformat=sample_fmts=dbl,astats=metadata=0:reset=0' -f null -
```

The merge ends at the prediction's authored horizon, matching the existing
comparison interval. This diagnostic does not replace any acceptance assertion.
Requests, class traces, process status, source provenance, probe hash, WAVs and
reports are generated evidence. All code and build instructions live here.

## Channel pressure

The upstream `sfizz_render` executable discards MIDI channel and polyphonic pressure.
`midi_pressure_probe` delivers the fixture's authored sample-frame events
directly to the unmodified sfizz synth. It renders two seconds of stereo
float audio at 48 kHz. The fixture records the direct events, the MIDI input
used by enge, and all three WAVs.

The dry output routing and beat LFO fixtures use the probe's optional final
channel count argument. The three-argument invocation renders two channels.
To test envelope callback timing, supply a block size after the channel count.
The default is 256 frames. The last callback is shortened when needed to
preserve the two-second render length.
For transport events, the probe accepts `frame T bpm 0` for tempo,
`frame B bar beat` for host position, and `frame S playing 0` for playback
state (`0` or `1`). Host position accepts a fractional beat within the bar.
Rebuild the probe from this checkout to run these fixtures.
Use `frame w value 0` for a signed MIDI pitch-wheel value.

With the same clean checkout and CMake configuration above, build the
`midi_pressure_probe` target and set `--sfizz-pressure-probe` to its
executable when running `reference_test/test_channel_pressure_reference.py`.
Use a writable copy of the pinned checkout when the original is read-only,
since sfizz's CMake configuration writes generated headers in the checkout.
With all submodules already present, `-DSFIZZ_GIT_SUBMODULE_CHECK=OFF`
keeps configuration from updating their metadata.

## Stereo effect input

Build the `effect_probe` target with the same configuration. It runs one
pinned effect on interleaved stereo float32 samples at 48 kHz in 256-frame
blocks. The two file arguments are followed by `type=...` and any static
effect opcodes as separate `name=value` arguments.

Pass its executable as `--sfizz-effect-probe` when running
`reference_test/test_distortion_effect_source.py` to compare both offline enge
backends with the pinned effect driven by the same input samples. The Fverb
reference tests use it to measure the predelay limit separately from the sampler.
