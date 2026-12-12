// Diagnostic client of the unchanged sfizz envelope, LFO and filter implementations.
#include "ADSREnvelope.h"
#include "Curve.h"
#include "EGDescription.h"
#include "LFO.h"
#include "LFOCommon.h"
#include "LFODescription.h"
#include "MidiState.h"
#include "Region.h"
#include "Resources.h"
#include "SfzFilter.h"
#include <algorithm>
#include <cmath>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <limits>
#include <string_view>
#include <vector>

// Keep diagnostic buffers bounded to one minute at 48 kHz.
constexpr int maxFrames = 60 * 48000;

static bool validRequest(int rate, int block, int frames, int delay)
{
    return rate > 0 && block > 0 && block <= maxFrames
        && frames > 0 && frames <= maxFrames && delay >= 0 && delay < block;
}

std::vector<float> lowpass(int rate, int block, float cutoff, float depth,
    const std::vector<float>& levels, const std::vector<float>& input)
{
    const auto frames = static_cast<int>(input.size());
    std::vector<float> frequencies(frames), filtered(frames);
    for (int i = 0; i < frames; ++i)
        frequencies[i] = cutoff * std::exp2(depth * levels[i] / 1200.0f);
    sfz::Filter filter;
    filter.init(rate);
    filter.setType(sfz::FilterType::kFilterLpf2p);
    filter.setChannels(1);
    filter.prepare(frequencies.front(), 0, 0);
    std::vector<float> resonance(block, 0), gain(block, 0);
    for (int at = 0; at < frames;) {
        const int count = std::min(block, frames - at);
        const float* source[] = {input.data() + at};
        float* destination[] = {filtered.data() + at};
        filter.processModulated(source, destination,
            frequencies.data() + at, resonance.data(), gain.data(), count);
        at += count;
    }
    return filtered;
}

int runLfo(const char* requestPath, const char* tracePath)
{
    std::ifstream request(requestPath);
    int rate, block, frames, triggerDelay, wave;
    float cutoff, depth;
    sfz::LFODescription description;
    if (!(request >> rate >> block >> frames >> triggerDelay >> cutoff >> depth >> description.freq >> wave)
        || !validRequest(rate, block, frames, triggerDelay)
        || wave < 0 || (wave > 7 && wave != 12)) {
        std::cerr << "invalid LFO probe request\n";
        return 2;
    }
    std::vector<float> input(frames), portable(frames), actual(frames);
    for (int i = 0; i < frames; ++i) {
        if (!(request >> input[i] >> portable[i])) {
            std::cerr << "missing source or portable LFO sample\n";
            return 2;
        }
    }
    sfz::Resources resources;
    resources.setSampleRate(rate);
    resources.setSamplesPerBlock(block);
    sfz::LFO oscillator(resources);
    description.sub[0].wave = static_cast<sfz::LFOWave>(wave);
    oscillator.configure(&description);
    oscillator.setSampleRate(rate);
    oscillator.start(triggerDelay);
    for (int at = 0; at < frames;) {
        const int count = std::min(block, frames - at);
        oscillator.process(absl::Span<float>(actual.data() + at, count));
        at += count;
    }
    const auto portableFilter = lowpass(rate, block, cutoff, depth, portable, input);
    const auto actualFilter = lowpass(rate, block, cutoff, depth, actual, input);
    std::ofstream trace(tracePath);
    trace << std::setprecision(std::numeric_limits<float>::max_digits10);
    for (int i = 0; i < frames; ++i)
        trace << actual[i] << ' ' << portableFilter[i] << ' ' << actualFilter[i] << '\n';
    trace.close();
    return trace ? 0 : 1;
}

int main(int argc, char** argv)
{
    if (argc == 4 && std::string_view(argv[1]) == "lfo")
        return runLfo(argv[2], argv[3]);
    if (argc != 3) {
        std::cerr << "usage: envelope_probe [lfo] REQUEST.txt TRACE.txt\n";
        return 2;
    }
    std::ifstream request(argv[1]);
    int rate, block, frames, gate, triggerDelay;
    sfz::EGDescription description;
    float cutoff, depth, amplitudeRelease;
    if (!(request >> rate >> block >> frames >> gate >> triggerDelay
          >> description.delay >> description.attack >> description.hold
          >> description.decay >> description.release >> description.start
          >> description.sustain >> cutoff >> depth >> amplitudeRelease)
        || !validRequest(rate, block, frames, triggerDelay) || gate < 0) {
        std::cerr << "invalid probe request\n";
        return 2;
    }
    std::vector<float> input(frames), portable(frames), actual(frames), amplitude(frames);
    for (int i = 0; i < frames; ++i) {
        if (!(request >> input[i] >> portable[i])) {
            std::cerr << "missing source or portable envelope sample\n";
            return 2;
        }
    }
    sfz::MidiState midi;
    sfz::CurveSet curves;
    sfz::Region region(0);
    sfz::ADSREnvelope envelope(midi, curves);
    envelope.reset(description, region, triggerDelay, 1.0f, float(rate));
    sfz::EGDescription amplitudeDescription;
    amplitudeDescription.sustain = 1;
    amplitudeDescription.release = amplitudeRelease;
    sfz::ADSREnvelope amplifier(midi, curves);
    amplifier.reset(amplitudeDescription, region, triggerDelay, 1.0f, float(rate));
    for (int at = 0; at < frames;) {
        const int count = std::min(block, frames - at);
        if (at <= gate && gate < at + count) {
            envelope.startRelease(gate - at);
            amplifier.startRelease(gate - at);
        }
        envelope.getBlock(absl::Span<float>(actual.data() + at, count));
        amplifier.getBlock(absl::Span<float>(amplitude.data() + at, count));
        at += count;
    }
    std::vector<float> amplified(frames);
    for (int i = 0; i < frames; ++i)
        amplified[i] = input[i] * amplitude[i];
    const auto portableFilter = lowpass(rate, block, cutoff, depth, portable, input);
    const auto actualFilter = lowpass(rate, block, cutoff, depth, actual, input);
    const auto amplifiedFilter = lowpass(rate, block, cutoff, depth, actual, amplified);
    std::ofstream trace(argv[2]);
    trace << std::setprecision(std::numeric_limits<float>::max_digits10);
    for (int i = 0; i < frames; ++i)
        trace << actual[i] << ' ' << portableFilter[i] << ' ' << actualFilter[i]
              << ' ' << amplitude[i] << ' ' << amplifiedFilter[i] << '\n';
    trace.close();
    return trace ? 0 : 1;
}
