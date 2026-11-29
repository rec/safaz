#include "sfizz.h"
#include <array>
#include <fstream>
#include <iostream>
#include <memory>

int main(int argc, char** argv)
{
    if (argc != 4) {
        std::cerr << "usage: midi_pressure_probe instrument.sfz events.txt stereo.f32\n";
        return 1;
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
    char type;
    auto readEvent = [&] { return bool(events >> frame >> type >> first >> second); };
    bool pending = readEvent();
    std::array<float, blockSize> left, right;
    float* channels[]{left.data(), right.data()};
    std::array<float, 2 * blockSize> interleaved;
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
                default: return 1;
            }
            pending = readEvent();
        }
        sfizz_render_block(synth, channels, 2, blockSize);
        for (int i = 0; i < blockSize; ++i) {
            interleaved[2 * i] = left[i];
            interleaved[2 * i + 1] = right[i];
        }
        output.write(reinterpret_cast<const char*>(interleaved.data()), sizeof(interleaved));
    }
    return !output || !events.eof() || pending;
}
