#include <stddef.h>
/* Freestanding libc subset used by the pure C core. No heap or stdio. */
void *memset(void *destination, int value, size_t count)
{
    unsigned char *out = destination;
    while (count--) *out++ = (unsigned char)value;
    return destination;
}

void *memcpy(void *destination, const void *source, size_t count)
{
    unsigned char *out = destination;
    const unsigned char *in = source;
    while (count--) *out++ = *in++;
    return destination;
}

void *memmove(void *destination, const void *source, size_t count)
{
    unsigned char *out = destination;
    const unsigned char *in = source;
    if (out < in) {
        while (count--) *out++ = *in++;
    } else if (out > in) {
        out += count;
        in += count;
        while (count--) *--out = *--in;
    }
    return destination;
}
