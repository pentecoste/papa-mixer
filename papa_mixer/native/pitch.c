/* papa-pitch.so: pitch and formant shift as a LADSPA effect, with the live
 * shifter of Rubber Band (4.0 or later), which is made for real time: fixed
 * blocks, no allocation or locking while it runs. About 60 ms of delay.
 *
 *   papa_pitch    Pitch      semitones, up or down
 *                 Formant    semitones the formants move, from where they were
 *                            (0 keeps the character of the voice; the same as
 *                            Pitch moves them along, as a plain pitch shift does)
 *                 Wobble     semitones the pitch wanders, at random, smoothly
 *                 Wobble rate (Hz) how often it changes direction
 *
 * Mono: PipeWire runs one instance per channel. Both draw the same "random"
 * wandering, so the channels stay together. */

#include <math.h>
#include <rubberband/rubberband-c.h>
#include <stdint.h>
#include <stdlib.h>

#include "ladspa.h"

enum { P_IN, P_OUT, P_PITCH, P_FORMANT, P_WOBBLE, P_WOBBLE_RATE, P_LATENCY, P_PORTS };

#define SEMITONES_MAX 24.0 /* in all, wobble included: a scale of 1/4 to 4 */

typedef struct {
    LADSPA_Data *port[P_PORTS];
    double rate;
    RubberBandLiveState shifter;
    unsigned block, pos;
    float *in, *out;
    uint32_t seed;
    double wander_from, wander_to, wander_t; /* -1…1, and where it is in between (0…1) */
} Pitch;

static double next_random(Pitch *p) { /* xorshift32, to -1…1 */
    p->seed ^= p->seed << 13;
    p->seed ^= p->seed >> 17;
    p->seed ^= p->seed << 5;
    return p->seed / 2147483647.5 - 1;
}

static LADSPA_Handle pitch_new(const LADSPA_Descriptor *d, unsigned long rate) {
    Pitch *p = calloc(1, sizeof(Pitch));
    if (!p)
        return NULL;
    p->rate = rate;
    rubberband_live_set_default_debug_level(0);
    p->shifter = rubberband_live_new(rate, 1, RubberBandLiveOptionWindowShort | RubberBandLiveOptionFormantPreserved);
    if (!p->shifter) {
        free(p);
        return NULL;
    }
    p->block = rubberband_live_get_block_size(p->shifter);
    p->in = calloc(p->block, sizeof(float));
    p->out = calloc(p->block, sizeof(float));
    if (!p->in || !p->out) {
        rubberband_live_delete(p->shifter);
        free(p->in);
        free(p->out);
        free(p);
        return NULL;
    }
    return p;
}

static void pitch_connect(LADSPA_Handle h, unsigned long port, LADSPA_Data *data) {
    ((Pitch *)h)->port[port] = data;
}

static void report_latency(Pitch *p) {
    if (p->port[P_LATENCY])
        *p->port[P_LATENCY] = p->block + rubberband_live_get_start_delay(p->shifter);
}

static void pitch_activate(LADSPA_Handle h) {
    Pitch *p = h;
    rubberband_live_reset(p->shifter);
    for (unsigned i = 0; i < p->block; i++)
        p->in[i] = p->out[i] = 0;
    p->pos = 0;
    p->seed = 0x9e3779b9;
    p->wander_from = 0;
    p->wander_to = next_random(p);
    p->wander_t = 0;
    report_latency(p);
}

/* Once a block (about 11 ms): the scales, with the wobble where it has got to. */
static void set_scales(Pitch *p) {
    double wobble = fmax(0, fmin(12, *p->port[P_WOBBLE]));
    double speed = fmax(0.01, fmin(20, *p->port[P_WOBBLE_RATE]));
    p->wander_t += p->block / p->rate * speed;
    while (p->wander_t >= 1) {
        p->wander_t -= 1;
        p->wander_from = p->wander_to;
        p->wander_to = next_random(p);
    }
    double smooth = (1 - cos(M_PI * p->wander_t)) / 2;
    double wander = p->wander_from + (p->wander_to - p->wander_from) * smooth;
    double semitones = *p->port[P_PITCH] + wobble * wander;
    semitones = fmax(-SEMITONES_MAX, fmin(SEMITONES_MAX, semitones));
    double formant = fmax(-SEMITONES_MAX, fmin(SEMITONES_MAX, *p->port[P_FORMANT]));
    double scale = pow(2, semitones / 12);
    rubberband_live_set_pitch_scale(p->shifter, scale);
    /* The shifter's formant scale counts from where a plain shift would put them. */
    rubberband_live_set_formant_scale(p->shifter, pow(2, formant / 12) / scale);
}

static void pitch_run(LADSPA_Handle h, unsigned long n) {
    Pitch *p = h;
    const LADSPA_Data *in = p->port[P_IN];
    LADSPA_Data *out = p->port[P_OUT];
    for (unsigned long i = 0; i < n; i++) {
        float x = in[i]; /* (in and out may be the same buffer) */
        out[i] = p->out[p->pos];
        p->in[p->pos] = x;
        if (++p->pos == p->block) {
            const float *const ins[1] = {p->in};
            float *const outs[1] = {p->out};
            set_scales(p);
            rubberband_live_shift(p->shifter, ins, outs);
            p->pos = 0;
        }
    }
    report_latency(p);
}

static void pitch_free(LADSPA_Handle h) {
    Pitch *p = h;
    rubberband_live_delete(p->shifter);
    free(p->in);
    free(p->out);
    free(p);
}

static const LADSPA_PortDescriptor pitch_ports[P_PORTS] = {
    AUDIO_IN, AUDIO_OUT, CONTROL_IN, CONTROL_IN, CONTROL_IN, CONTROL_IN, CONTROL_OUT,
};
static const char *const pitch_names[P_PORTS] = {
    "In", "Out", "Pitch", "Formant", "Wobble", "Wobble rate (Hz)", "latency",
};
static const LADSPA_PortRangeHint pitch_hints[P_PORTS] = {
    {0, 0, 0},
    {0, 0, 0},
    {BOUNDED | LADSPA_HINT_DEFAULT_0, -SEMITONES_MAX, SEMITONES_MAX},
    {BOUNDED | LADSPA_HINT_DEFAULT_0, -SEMITONES_MAX, SEMITONES_MAX},
    {BOUNDED | LADSPA_HINT_DEFAULT_0, 0, 12},
    {BOUNDED | LADSPA_HINT_LOGARITHMIC | LADSPA_HINT_DEFAULT_1, 0.01f, 20},
    {0, 0, 0},
};

static const LADSPA_Descriptor descriptor = {
    0x50617003, "papa_pitch", LADSPA_PROPERTY_HARD_RT_CAPABLE, "Papa Mixer pitch shift", "Papa Mixer", "Papa Mixer",
    P_PORTS, pitch_ports, pitch_names, pitch_hints, NULL,
    pitch_new, pitch_connect, pitch_activate, pitch_run, NULL, NULL, NULL, pitch_free,
};

const LADSPA_Descriptor *ladspa_descriptor(unsigned long index) {
    return index == 0 ? &descriptor : NULL;
}
