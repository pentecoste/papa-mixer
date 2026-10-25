/* papa-fx.so: Papa Mixer's own LADSPA effects that need nothing but libm.
 *
 *   papa_chorus   copies of the voice through delays that move a little (each
 *                 a slightly detuned copy): chorus, doubling, vibrato
 *   papa_crusher  fewer bits and a lower sample rate, for the sound of old
 *                 consoles and toys
 *   papa_limiter  nothing louder than the ceiling: it looks 1.5 ms ahead and
 *                 turns down before a peak, instead of clipping it
 *   papa_level    auto volume: the loudness measured as EBU R128 does
 *                 (K-weighted, 400 ms), brought slowly to a target, held
 *                 where it was through pauses
 *
 * PipeWire's builtin filters cannot do these: their delay only changes once a
 * cycle, none of them rounds, nothing in a graph can look ahead or hold a
 * value. Mono, like every filter of the graph (it runs one instance per
 * channel); both instances do exactly the same thing. */

#include <math.h>
#include <stdlib.h>

#include "ladspa.h"

#define TAU 6.283185307179586

/* ---------------------------------------------------------------- chorus */

#define VOICES 4

enum { CH_IN, CH_OUT, CH_VOICES, CH_DETUNE, CH_RATE, CH_DELAY, CH_MIX, CH_PORTS };

/* Each copy has its own delay, speed and starting point, so they never move together. */
static const double SPREAD[VOICES] = {1.0, 1.31, 1.73, 2.13};
static const double SPEED[VOICES] = {1.0, 1.17, 0.83, 1.41};

typedef struct {
    LADSPA_Data *port[CH_PORTS];
    double rate;
    float *buf;
    unsigned mask, w;
    double phase[VOICES];
    double base[VOICES], depth[VOICES]; /* in samples, gliding to the values set */
    double glide;
    int fresh;
} Chorus;

static LADSPA_Handle chorus_new(const LADSPA_Descriptor *d, unsigned long rate) {
    Chorus *c = calloc(1, sizeof(Chorus));
    if (!c)
        return NULL;
    c->rate = rate;
    unsigned size = 1;
    while (size < rate / 4) /* 250 ms: the longest delay is under 220 ms */
        size <<= 1;
    c->buf = calloc(size, sizeof(float));
    if (!c->buf) {
        free(c);
        return NULL;
    }
    c->mask = size - 1;
    c->glide = 1 - exp(-1 / (0.05 * rate));
    return c;
}

static void chorus_connect(LADSPA_Handle h, unsigned long port, LADSPA_Data *data) {
    ((Chorus *)h)->port[port] = data;
}

static void chorus_activate(LADSPA_Handle h) {
    Chorus *c = h;
    for (unsigned i = 0; i <= c->mask; i++)
        c->buf[i] = 0;
    c->w = 0;
    for (int v = 0; v < VOICES; v++)
        c->phase[v] = TAU * v / VOICES;
    c->fresh = 1;
}

static void chorus_run(LADSPA_Handle h, unsigned long n) {
    Chorus *c = h;
    const LADSPA_Data *in = c->port[CH_IN];
    LADSPA_Data *out = c->port[CH_OUT];
    int voices = (int)lrintf(*c->port[CH_VOICES]);
    voices = voices < 1 ? 1 : voices > VOICES ? VOICES : voices;
    double detune = fmax(0, fmin(100, *c->port[CH_DETUNE]));
    double speed = fmax(0.01, fmin(20, *c->port[CH_RATE]));
    double delay = fmax(1, fmin(50, *c->port[CH_DELAY])) / 1000 * c->rate;
    float mix = fmaxf(0, fminf(1, *c->port[CH_MIX]));
    /* Equal power: the copies are not quite the voice, so at 50 % neither gets quieter. */
    float dry = cosf(mix * (float)TAU / 4), wet_gain = sinf(mix * (float)TAU / 4) / sqrtf(voices);

    /* A delay moving as d(t) = base + depth·sin(2π f t) bends the pitch by up to
     * 2π f depth (as a ratio): the depth that gives the detune asked for. */
    double base[VOICES], depth[VOICES], step[VOICES];
    for (int v = 0; v < VOICES; v++) {
        double f = speed * SPEED[v];
        base[v] = delay * SPREAD[v];
        depth[v] = fmin((pow(2, detune / 1200) - 1) / (TAU * f) * c->rate, 0.9 * base[v]);
        step[v] = TAU * f / c->rate;
        if (c->fresh) {
            c->base[v] = base[v];
            c->depth[v] = depth[v];
        }
    }
    c->fresh = 0;

    for (unsigned long i = 0; i < n; i++) {
        float x = in[i];
        c->buf[c->w] = x;
        float wet = 0;
        for (int v = 0; v < voices; v++) {
            c->base[v] += c->glide * (base[v] - c->base[v]);
            c->depth[v] += c->glide * (depth[v] - c->depth[v]);
            double pos = c->w - (c->base[v] + c->depth[v] * sin(c->phase[v]));
            c->phase[v] += step[v];
            if (c->phase[v] >= TAU)
                c->phase[v] -= TAU;
            if (pos < 0)
                pos += c->mask + 1;
            unsigned k = (unsigned)pos;
            float frac = (float)(pos - k), a = c->buf[k & c->mask], b = c->buf[(k + 1) & c->mask];
            wet += a + (b - a) * frac;
        }
        c->w = (c->w + 1) & c->mask;
        out[i] = dry * x + wet_gain * wet;
    }
}

static void chorus_free(LADSPA_Handle h) {
    Chorus *c = h;
    free(c->buf);
    free(c);
}

static const LADSPA_PortDescriptor chorus_ports[CH_PORTS] = {
    AUDIO_IN, AUDIO_OUT, CONTROL_IN, CONTROL_IN, CONTROL_IN, CONTROL_IN, CONTROL_IN,
};
static const char *const chorus_names[CH_PORTS] = {
    "In", "Out", "Voices", "Detune (cents)", "Rate (Hz)", "Delay (ms)", "Mix",
};
static const LADSPA_PortRangeHint chorus_hints[CH_PORTS] = {
    {0, 0, 0},
    {0, 0, 0},
    {BOUNDED | LADSPA_HINT_INTEGER | LADSPA_HINT_DEFAULT_MINIMUM, 1, VOICES},
    {BOUNDED | LADSPA_HINT_DEFAULT_MIDDLE, 0, 100},
    {BOUNDED | LADSPA_HINT_LOGARITHMIC | LADSPA_HINT_DEFAULT_1, 0.01f, 20},
    {BOUNDED | LADSPA_HINT_DEFAULT_MIDDLE, 1, 50},
    {BOUNDED | LADSPA_HINT_DEFAULT_MIDDLE, 0, 1},
};

/* ------------------------------------------------------------ bitcrusher */

enum { CR_IN, CR_OUT, CR_BITS, CR_RATE, CR_MIX, CR_PORTS };

typedef struct {
    LADSPA_Data *port[CR_PORTS];
    double rate, phase;
    float held;
} Crusher;

static LADSPA_Handle crusher_new(const LADSPA_Descriptor *d, unsigned long rate) {
    Crusher *c = calloc(1, sizeof(Crusher));
    if (c)
        c->rate = rate;
    return c;
}

static void crusher_connect(LADSPA_Handle h, unsigned long port, LADSPA_Data *data) {
    ((Crusher *)h)->port[port] = data;
}

static void crusher_activate(LADSPA_Handle h) {
    Crusher *c = h;
    c->phase = 1; /* take the first sample */
    c->held = 0;
}

static void crusher_run(LADSPA_Handle h, unsigned long n) {
    Crusher *c = h;
    const LADSPA_Data *in = c->port[CR_IN];
    LADSPA_Data *out = c->port[CR_OUT];
    float bits = fmaxf(1, fminf(24, *c->port[CR_BITS]));
    float step = exp2f(1 - bits); /* -1…1 in 2^bits levels */
    double advance = fmin(1, fmax(1, *c->port[CR_RATE]) / c->rate);
    float mix = fmaxf(0, fminf(1, *c->port[CR_MIX]));
    for (unsigned long i = 0; i < n; i++) {
        float x = in[i];
        c->phase += advance;
        if (c->phase >= 1) {
            c->phase -= 1;
            c->held = step * floorf(x / step + 0.5f);
        }
        out[i] = (1 - mix) * x + mix * c->held;
    }
}

static void free_instance(LADSPA_Handle h) {
    free(h);
}

static const LADSPA_PortDescriptor crusher_ports[CR_PORTS] = {
    AUDIO_IN, AUDIO_OUT, CONTROL_IN, CONTROL_IN, CONTROL_IN,
};
static const char *const crusher_names[CR_PORTS] = {"In", "Out", "Bits", "Rate (Hz)", "Mix"};
static const LADSPA_PortRangeHint crusher_hints[CR_PORTS] = {
    {0, 0, 0},
    {0, 0, 0},
    {BOUNDED | LADSPA_HINT_DEFAULT_MIDDLE, 1, 24},
    {BOUNDED | LADSPA_HINT_LOGARITHMIC | LADSPA_HINT_DEFAULT_MAXIMUM, 100, 192000},
    {BOUNDED | LADSPA_HINT_DEFAULT_1, 0, 1},
};

/* --------------------------------------------------------------- limiter */

enum { LI_IN, LI_OUT, LI_GAIN, LI_CEILING, LI_RELEASE, LI_LATENCY, LI_PORTS };

#define LOOKAHEAD 0.0015 /* seconds */
#define SPAN_MAX 512     /* lookahead + 1, in samples, at most */

/* At each sample, the gain that keeps it under the ceiling. The gain applied
 * to a sample leaving the delay is the average, over the lookahead, of the
 * smallest of those needed over the lookahead before: every value averaged
 * is at most what that sample needs, so it never goes over; and the gain
 * gets there smoothly, in the lookahead's time. Then it comes back up with
 * the release time. */
typedef struct {
    LADSPA_Data *port[LI_PORTS];
    double rate;
    unsigned span, pos;    /* lookahead + 1 samples; where we are in the rings */
    float audio[SPAN_MAX]; /* the input, read back a lookahead later */
    float need[SPAN_MAX];  /* the gain each sample needs */
    float held[SPAN_MAX];  /* the gain after the release, to be averaged */
    float gain;
    double sum;            /* of held */
} Limiter;

static LADSPA_Handle limiter_new(const LADSPA_Descriptor *d, unsigned long rate) {
    Limiter *l = calloc(1, sizeof(Limiter));
    if (!l)
        return NULL;
    l->rate = rate;
    unsigned ahead = (unsigned)lround(LOOKAHEAD * rate);
    l->span = (ahead < SPAN_MAX ? ahead : SPAN_MAX - 1) + 1;
    return l;
}

static void limiter_connect(LADSPA_Handle h, unsigned long port, LADSPA_Data *data) {
    ((Limiter *)h)->port[port] = data;
}

static void limiter_activate(LADSPA_Handle h) {
    Limiter *l = h;
    for (unsigned i = 0; i < l->span; i++) {
        l->audio[i] = 0;
        l->need[i] = l->held[i] = 1;
    }
    l->pos = 0;
    l->gain = 1;
    l->sum = l->span;
    if (l->port[LI_LATENCY])
        *l->port[LI_LATENCY] = l->span - 1;
}

static void limiter_run(LADSPA_Handle h, unsigned long n) {
    Limiter *l = h;
    const LADSPA_Data *in = l->port[LI_IN];
    LADSPA_Data *out = l->port[LI_OUT];
    float drive = powf(10, fmaxf(-24, fminf(36, *l->port[LI_GAIN])) / 20);
    float ceiling = powf(10, fmaxf(-60, fminf(0, *l->port[LI_CEILING])) / 20);
    double release = fmax(0.001, fmin(10, *l->port[LI_RELEASE] / 1000));
    float rise = (float)(1 - exp(-1 / (release * l->rate)));
    unsigned span = l->span;
    for (unsigned long i = 0; i < n; i++) {
        float x = in[i] * drive, a = fabsf(x);
        unsigned pos = l->pos, oldest = pos + 1 == span ? 0 : pos + 1;
        l->audio[pos] = x;
        l->need[pos] = a > ceiling ? ceiling / a : 1;
        float least = 1;
        for (unsigned k = 0; k < span; k++)
            least = fminf(least, l->need[k]);
        if (least < l->gain || least - l->gain < 1e-6f)
            l->gain = least;
        else
            l->gain += rise * (least - l->gain);
        l->sum += l->gain - l->held[pos];
        l->held[pos] = l->gain;
        float y = l->audio[oldest] * (float)(l->sum / span);
        out[i] = fmaxf(-ceiling, fminf(ceiling, y)); /* (only rounding could get past) */
        l->pos = oldest;
    }
    if (l->port[LI_LATENCY])
        *l->port[LI_LATENCY] = span - 1;
}

static const LADSPA_PortDescriptor limiter_ports[LI_PORTS] = {
    AUDIO_IN, AUDIO_OUT, CONTROL_IN, CONTROL_IN, CONTROL_IN, CONTROL_OUT,
};
static const char *const limiter_names[LI_PORTS] = {
    "In", "Out", "Gain (dB)", "Ceiling (dB)", "Release (ms)", "latency",
};
static const LADSPA_PortRangeHint limiter_hints[LI_PORTS] = {
    {0, 0, 0},
    {0, 0, 0},
    {BOUNDED | LADSPA_HINT_DEFAULT_0, -24, 36},
    {BOUNDED | LADSPA_HINT_DEFAULT_0, -60, 0},
    {BOUNDED | LADSPA_HINT_LOGARITHMIC | LADSPA_HINT_DEFAULT_MIDDLE, 1, 10000},
    {0, 0, 0},
};

/* ----------------------------------------------------------- auto volume */

enum { LV_IN, LV_OUT, LV_TARGET, LV_BOOST, LV_GATE, LV_RESPONSE, LV_PORTS };

#define MAX_CUT 24.0 /* dB */
#define BLOCKS 4     /* of 100 ms: the 400 ms of EBU R128's momentary loudness */

typedef struct {
    double b0, b1, b2, a1, a2, z1, z2;
} Biquad;

static double biquad(Biquad *f, double x) {
    double y = f->b0 * x + f->z1;
    f->z1 = f->b1 * x - f->a1 * y + f->z2;
    f->z2 = f->b2 * x - f->a2 * y;
    if (fabs(f->z1) < 1e-30) /* no denormals after a long silence */
        f->z1 = 0;
    if (fabs(f->z2) < 1e-30)
        f->z2 = 0;
    return y;
}

typedef struct {
    LADSPA_Data *port[LV_PORTS];
    double rate;
    Biquad shelf, highpass; /* K-weighting (ITU-R BS.1770) */
    unsigned block, count;
    double power[BLOCKS], sum; /* mean squares of the last blocks; the current block's sum */
    unsigned slot, filled;
    double want, gain; /* where the gain goes, where it is (dB) */
} Level;

static LADSPA_Handle level_new(const LADSPA_Descriptor *d, unsigned long rate) {
    Level *v = calloc(1, sizeof(Level));
    if (!v)
        return NULL;
    v->rate = rate;
    v->block = rate / 10;
    /* The K-weighting filters for any rate, as libebur128 makes them. */
    double f0 = 1681.974450955533, g = 3.999843853973347, q = 0.7071752369554196;
    double k = tan(M_PI * f0 / rate), vh = pow(10, g / 20), vb = pow(vh, 0.4996667741545416);
    double a0 = 1 + k / q + k * k;
    v->shelf = (Biquad){(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0,
                        2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0, 0, 0};
    f0 = 38.13547087602444, q = 0.5003270373238773;
    k = tan(M_PI * f0 / rate);
    a0 = 1 + k / q + k * k;
    v->highpass = (Biquad){1, -2, 1, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0, 0, 0};
    return v;
}

static void level_connect(LADSPA_Handle h, unsigned long port, LADSPA_Data *data) {
    ((Level *)h)->port[port] = data;
}

static void level_activate(LADSPA_Handle h) {
    Level *v = h;
    v->shelf.z1 = v->shelf.z2 = v->highpass.z1 = v->highpass.z2 = 0;
    v->count = v->slot = v->filled = 0;
    v->sum = 0;
    v->want = v->gain = 0;
}

static void level_run(LADSPA_Handle h, unsigned long n) {
    Level *v = h;
    const LADSPA_Data *in = v->port[LV_IN];
    LADSPA_Data *out = v->port[LV_OUT];
    double target = fmax(-70, fmin(0, *v->port[LV_TARGET]));
    double boost = fmax(0, fmin(40, *v->port[LV_BOOST]));
    double gate = fmax(-100, fmin(0, *v->port[LV_GATE]));
    double response = fmax(0.1, fmin(60, *v->port[LV_RESPONSE]));
    /* Up as slowly as asked, down five times faster: too loud is worse than too quiet. */
    double up = 1 - exp(-1 / (response * v->rate)), down = 1 - exp(-5 / (response * v->rate));
    for (unsigned long i = 0; i < n; i++) {
        float x = in[i];
        double y = biquad(&v->highpass, biquad(&v->shelf, x));
        v->sum += y * y;
        if (++v->count == v->block) {
            v->power[v->slot] = v->sum / v->block;
            v->slot = (v->slot + 1) % BLOCKS;
            v->filled += v->filled < BLOCKS;
            v->sum = 0;
            v->count = 0;
            if (v->filled == BLOCKS) {
                double power = 0;
                for (int b = 0; b < BLOCKS; b++)
                    power += v->power[b] / BLOCKS;
                double loudness = -0.691 + 10 * log10(power + 1e-20);
                if (loudness > gate)
                    v->want = fmax(-MAX_CUT, fmin(boost, target - loudness));
                else /* a pause, or noise: the gain stays where it is */
                    v->want = v->gain;
            }
        }
        v->want = fmin(v->want, boost); /* (when the boost allowed is turned down) */
        v->gain += (v->want < v->gain ? down : up) * (v->want - v->gain);
        out[i] = x * (float)exp(v->gain * (M_LN10 / 20));
    }
}

static const LADSPA_PortDescriptor level_ports[LV_PORTS] = {
    AUDIO_IN, AUDIO_OUT, CONTROL_IN, CONTROL_IN, CONTROL_IN, CONTROL_IN,
};
static const char *const level_names[LV_PORTS] = {
    "In", "Out", "Target (LUFS)", "Max boost (dB)", "Gate (LUFS)", "Response (s)",
};
static const LADSPA_PortRangeHint level_hints[LV_PORTS] = {
    {0, 0, 0},
    {0, 0, 0},
    {BOUNDED | LADSPA_HINT_DEFAULT_MIDDLE, -70, 0},
    {BOUNDED | LADSPA_HINT_DEFAULT_MIDDLE, 0, 40},
    {BOUNDED | LADSPA_HINT_DEFAULT_MIDDLE, -100, 0},
    {BOUNDED | LADSPA_HINT_LOGARITHMIC | LADSPA_HINT_DEFAULT_1, 0.1f, 60},
};

/* ------------------------------------------------------------------------ */

static const LADSPA_Descriptor descriptors[] = {
    {0x50617001, "papa_chorus", LADSPA_PROPERTY_HARD_RT_CAPABLE, "Papa Mixer chorus", "Papa Mixer", "Papa Mixer",
     CH_PORTS, chorus_ports, chorus_names, chorus_hints, NULL,
     chorus_new, chorus_connect, chorus_activate, chorus_run, NULL, NULL, NULL, chorus_free},
    {0x50617002, "papa_crusher", LADSPA_PROPERTY_HARD_RT_CAPABLE, "Papa Mixer bitcrusher", "Papa Mixer", "Papa Mixer",
     CR_PORTS, crusher_ports, crusher_names, crusher_hints, NULL,
     crusher_new, crusher_connect, crusher_activate, crusher_run, NULL, NULL, NULL, free_instance},
    {0x50617004, "papa_limiter", LADSPA_PROPERTY_HARD_RT_CAPABLE, "Papa Mixer limiter", "Papa Mixer", "Papa Mixer",
     LI_PORTS, limiter_ports, limiter_names, limiter_hints, NULL,
     limiter_new, limiter_connect, limiter_activate, limiter_run, NULL, NULL, NULL, free_instance},
    {0x50617005, "papa_level", LADSPA_PROPERTY_HARD_RT_CAPABLE, "Papa Mixer auto volume", "Papa Mixer", "Papa Mixer",
     LV_PORTS, level_ports, level_names, level_hints, NULL,
     level_new, level_connect, level_activate, level_run, NULL, NULL, NULL, free_instance},
};

const LADSPA_Descriptor *ladspa_descriptor(unsigned long index) {
    return index < sizeof(descriptors) / sizeof(*descriptors) ? &descriptors[index] : NULL;
}
