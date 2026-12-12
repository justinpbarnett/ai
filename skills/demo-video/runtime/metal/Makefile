CC := clang

C_WARN := -Wall -Wextra -Werror
C_STD  := -std=c99
OBJC_FLAGS := -fobjc-arc

FRAMEWORKS := -framework Foundation -framework Metal -framework CoreGraphics -framework CoreText -framework ImageIO -framework CoreFoundation
LDFLAGS := -lm $(FRAMEWORKS)

RELEASE_OPT := -O3
DEBUG_FLAGS := -g -O1 -fsanitize=address,undefined -fno-omit-frame-pointer

C_SRCS := scene.c ffmpeg_pipe.c main.c
M_SRCS := metal_renderer.m

TARGET := demo-metal
DEBUG_TARGET := demo-metal-debug
TEST_TARGET := test-scene-debug

.PHONY: all release debug test clean

all: release

release: $(TARGET)

$(TARGET): $(C_SRCS) $(M_SRCS) scene.h shaders.h ffmpeg_pipe.h metal_renderer.h
	$(CC) $(C_STD) $(C_WARN) $(RELEASE_OPT) -c scene.c -o scene.o
	$(CC) $(C_STD) $(C_WARN) $(RELEASE_OPT) -c ffmpeg_pipe.c -o ffmpeg_pipe.o
	$(CC) $(C_STD) $(C_WARN) $(RELEASE_OPT) -c main.c -o main.o
	$(CC) $(C_WARN) $(OBJC_FLAGS) $(RELEASE_OPT) -c metal_renderer.m -o metal_renderer.o
	$(CC) $(RELEASE_OPT) scene.o ffmpeg_pipe.o main.o metal_renderer.o -o $(TARGET) $(LDFLAGS)
	rm -f scene.o ffmpeg_pipe.o main.o metal_renderer.o

debug: $(DEBUG_TARGET)

$(DEBUG_TARGET): $(C_SRCS) $(M_SRCS) scene.h shaders.h ffmpeg_pipe.h metal_renderer.h
	$(CC) $(C_STD) $(C_WARN) $(DEBUG_FLAGS) -c scene.c -o scene.dbg.o
	$(CC) $(C_STD) $(C_WARN) $(DEBUG_FLAGS) -c ffmpeg_pipe.c -o ffmpeg_pipe.dbg.o
	$(CC) $(C_STD) $(C_WARN) $(DEBUG_FLAGS) -c main.c -o main.dbg.o
	$(CC) $(C_WARN) $(OBJC_FLAGS) $(DEBUG_FLAGS) -c metal_renderer.m -o metal_renderer.dbg.o
	$(CC) $(DEBUG_FLAGS) scene.dbg.o ffmpeg_pipe.dbg.o main.dbg.o metal_renderer.dbg.o -o $(DEBUG_TARGET) $(LDFLAGS)
	rm -f scene.dbg.o ffmpeg_pipe.dbg.o main.dbg.o metal_renderer.dbg.o

test: $(TEST_TARGET)
	./$(TEST_TARGET)

$(TEST_TARGET): scene.c test_scene.c scene.h
	$(CC) $(C_STD) $(C_WARN) $(DEBUG_FLAGS) scene.c test_scene.c -o $(TEST_TARGET) -lm

clean:
	rm -f $(TARGET) $(DEBUG_TARGET) $(TEST_TARGET) *.o
