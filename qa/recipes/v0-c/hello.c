#include <stdio.h>
#include <zlib.h>

int main(void) {
    printf("qa-hello ok, zlib %s\n", zlibVersion());
    return 0;
}
