CC = clang
COMMON = -std=c99 -Wall -Wextra -Werror -ffp-contract=off -pthread -ffile-prefix-map="$(CURDIR)"=.
LIB = ../libwindsim.so

$(LIB): windsim.c windsim.h Makefile
	$(CC) $(COMMON) -O3 -fPIC -shared windsim.c -o $@ -lm

.PHONY: sanitize clean
sanitize: windsim.c windsim.h ../../tests/sanitize.c
	$(CC) $(COMMON) -O1 -fsanitize=address,undefined -fno-omit-frame-pointer -I. windsim.c ../../tests/sanitize.c -o sanitize -lm
	UBSAN_OPTIONS=halt_on_error=1 ./sanitize

clean:
	$(RM) $(LIB) sanitize
