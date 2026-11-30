#include "sfizz.h"
#include <array>
#include <charconv>
#include <cstring>
#include <fstream>
#include <iostream>
#include <memory>
#include <vector>

int main(int argc, char** argv)
{
    if (argc != 4 && argc != 5) {
        std::cerr << "usage: midi_pressure_probe instrument.sfz events.txt output.f32 [channels]\n";
        return 1;
    }
    int channelCount = 2;
    if (argc == 5) {
        const auto end = argv[4] + std::strlen(argv[4]);
        const auto parsed = std::from_chars(argv[4], end, channelCount);
        if (parsed.ec != std::errc{} || parsed.ptr != end || channelCount < 2
            || channelCount > 32 || channelCount % 2 != 0) {
            std::cerr << "channels must be an even integer from 2 to 32\n";
            return 1;
        }
    }
    constexpr int blockSize = 256;
    constexpr int rate = 48000;
    constexpr int duration = rate * 2;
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
    auto readEvent = [&] {
        if (!(events >> frame >> type >> first))
            return false;
        return type == 'B' ? bool(events >> beat) : bool(events >> second);
    };
    bool pending = readEvent();
    std::vector<std::array<float, blockSize>> planar(channelCount);
    std::vector<float*> channels(channelCount);
    for (int channel = 0; channel < channelCount; ++channel)
        channels[channel] = planar[channel].data();
    std::vector<float> interleaved(channelCount * blockSize);
    for (int start = 0; start < duration; start += blockSize) {
        while (pending && frame < start + blockSize) {
            if (frame < start)
                return 1;
            const int offset = frame - start;
            switch (type) {
                case 'n': sfizz_send_note_on(synth, offset, first, second); break;
                case 'f': sfizz_send_note_off(synth, offset, first, second); break;
                case 'c': sfizz_send_cc(synth, offset, first, second); break;
                case 'p': sfizz_send_channel_aftertouch(synth, offset, first); break;
                case 'k': sfizz_send_poly_aftertouch(synth, offset, first, second); break;
                case 'T': sfizz_send_bpm_tempo(synth, offset, first); break;
                case 'B': sfizz_send_time_position(synth, offset, first, beat); break;
                case 'S': sfizz_send_playback_state(synth, offset, first); break;
                default: return 1;
            }
            pending = readEvent();
        }
        sfizz_render_block(synth, channels.data(), channelCount, blockSize);
        for (int i = 0; i < blockSize; ++i) {
            for (int channel = 0; channel < channelCount; ++channel)
                interleaved[channelCount * i + channel] = planar[channel][i];
        }
        output.write(reinterpret_cast<const char*>(interleaved.data()),
            interleaved.size() * sizeof(float));
    }
    return !output || !events.eof() || pending;
}
