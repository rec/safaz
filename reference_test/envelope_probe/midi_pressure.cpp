#include "sfizz.h"
#include <algorithm>
#include <charconv>
#include <cstring>
#include <fstream>
#include <iostream>
#include <memory>
#include <vector>

static bool readInteger(const char* text, int& value)
{
    const auto end = text + std::strlen(text);
    const auto parsed = std::from_chars(text, end, value);
    return parsed.ec == std::errc{} && parsed.ptr == end;
}

int main(int argc, char** argv)
{
    if (argc < 4 || argc > 6) {
        std::cerr << "usage: midi_pressure_probe instrument.sfz events.txt output.f32 [channels [block-frames]]\n";
        return 1;
    }
    int channelCount = 2;
    if (argc >= 5) {
        if (!readInteger(argv[4], channelCount) || channelCount < 2
            || channelCount > 32 || channelCount % 2 != 0) {
            std::cerr << "channels must be an even integer from 2 to 32\n";
            return 1;
        }
    }
    constexpr int rate = 48000;
    constexpr int duration = rate * 2;
    int blockSize = 256;
    if (argc == 6 && (!readInteger(argv[5], blockSize) || blockSize <= 0 || blockSize > duration)) {
        std::cerr << "block-frames must be a positive integer no greater than the render duration\n";
        return 1;
    }
    std::ifstream events(argv[2]);
    std::ofstream output(argv[3], std::ios::binary);
    std::unique_ptr<sfizz_synth_t, decltype(&sfizz_free)> owner(sfizz_create_synth(), sfizz_free);
    auto* synth = owner.get();
    if (!events || !output || !synth)
        return 1;
    sfizz_set_samples_per_block(synth, blockSize);
    sfizz_set_sample_rate(synth, rate);
    sfizz_set_sample_quality(synth, SFIZZ_PROCESS_FREEWHEELING, 1);
    sfizz_set_num_voices(synth, 64);
    sfizz_enable_freewheeling(synth);
    if (!sfizz_load_file(synth, argv[1]))
        return 1;

    int frame, first, second;
    double beat;
    char type;
    bool pending = false;
    auto readEvent = [&] {
        events >> std::ws;
        pending = !events.eof();
        if (!pending)
            return !events.bad();
        if (!(events >> frame >> type >> first))
            return false;
        return type == 'B' ? bool(events >> beat) : bool(events >> second);
    };
    if (!readEvent())
        return 1;
    std::vector<std::vector<float>> planar(channelCount, std::vector<float>(blockSize));
    std::vector<float*> channels(channelCount);
    for (int channel = 0; channel < channelCount; ++channel)
        channels[channel] = planar[channel].data();
    std::vector<float> interleaved(channelCount * blockSize);
    for (int start = 0; start < duration; start += blockSize) {
        const int frames = std::min(blockSize, duration - start);
        while (pending && frame < start + frames) {
            if (frame < start)
                return 1;
            const int offset = frame - start;
            switch (type) {
                case 'n': sfizz_send_note_on(synth, offset, first, second); break;
                case 'f': sfizz_send_note_off(synth, offset, first, second); break;
                case 'c': sfizz_send_cc(synth, offset, first, second); break;
                case 'P': sfizz_send_program_change(synth, offset, first); break;
                case 'w': sfizz_send_pitch_wheel(synth, offset, first); break;
                case 'p': sfizz_send_channel_aftertouch(synth, offset, first); break;
                case 'k': sfizz_send_poly_aftertouch(synth, offset, first, second); break;
                case 'T': sfizz_send_bpm_tempo(synth, offset, first); break;
                case 'B': sfizz_send_time_position(synth, offset, first, beat); break;
                case 'S': sfizz_send_playback_state(synth, offset, first); break;
                default: return 1;
            }
            if (!readEvent())
                return 1;
        }
        sfizz_render_block(synth, channels.data(), channelCount, frames);
        for (int i = 0; i < frames; ++i) {
            for (int channel = 0; channel < channelCount; ++channel)
                interleaved[channelCount * i + channel] = planar[channel][i];
        }
        output.write(reinterpret_cast<const char*>(interleaved.data()),
            channelCount * frames * sizeof(float));
    }
    output.close();
    return !output || pending;
}
