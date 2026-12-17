/* STM32F103C8 only. Explicit -Persistent build. Linker reserves pages 62/63. */
#include "config_store.h"
#define REG(addr) (*(volatile uint32_t *)(addr))
#define KEYR REG(0x40022004U)
#define SR REG(0x4002200cU)
#define CR REG(0x40022010U)
#define AR REG(0x40022014U)
#define BASE 0x0800f800U
#define WORD(i) (*(volatile uint16_t *)(BASE + 2U*(i)))

static bool begin(void)
{
    if (*(volatile uint16_t *)0x1ffff7e0U != 64U || (SR & 1U)) return false;
    if (CR & 0x80U) {
        KEYR = 0x45670123U;
        KEYR = 0xcdef89abU;
    }
    if (CR & 0x80U) return false;
    SR = 0x34U;
    return true;
}

static bool finish(void)
{
    /* Same-bank flash fetch stalls during program/erase. IWDG is not fed here. */
    while (SR & 1U) {}
    bool ok = (SR & 0x34U) == 0x20U;
    CR = 0x80U;
    return ok;
}

static uint16_t read_word(unsigned i) { return WORD(i); }
static bool program(unsigned i, uint16_t value)
{
    if (i >= 1024 || WORD(i) != 0xffffU) return false;
    if (value == 0xffffU) return true;
    if (!begin()) return false;
    CR = 1U;
    WORD(i) = value;
    return finish() && WORD(i)==value;
}

static bool erase(unsigned page)
{
    if (page >= 2 || !begin()) return false;
    CR = 2U;
    AR = BASE + 1024U*page;
    CR |= 0x40U;
    if (!finish()) return false;
    for (unsigned i=0; i<512; i++)
        if (WORD(page*512+i)!=0xffffU) return false;
    return true;
}

const config_store board_storage = {read_word,program,erase};
