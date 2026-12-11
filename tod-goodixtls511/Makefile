CC ?= gcc
PKG_CONFIG ?= pkg-config

TARGET = libfprint-2-tod1-goodixtls511.so
TEST_BIN = test_tod_load
DEVICE_TEST_BIN = tod_device_test

SRCS = \
	goodix.c \
	goodix511.c \
	goodix5xx.c \
	goodix_proto.c \
	goodixtls.c \
	sigfm.c

OBJS = $(SRCS:.c=.o)

PLUGIN_CFLAGS := -fPIC -O2 -Wall -Wextra $(shell $(PKG_CONFIG) --cflags libfprint-2-tod-1 gnutls gio-2.0 gusb)
PLUGIN_LIBS := $(shell $(PKG_CONFIG) --libs libfprint-2-tod-1 gnutls gio-2.0 gusb) -lm

TEST_CFLAGS := -O2 -Wall -Wextra $(shell $(PKG_CONFIG) --cflags libfprint-2 glib-2.0)
TEST_LIBS := $(shell $(PKG_CONFIG) --libs libfprint-2 glib-2.0)

.PHONY: all clean test

all: $(TARGET) $(TEST_BIN) $(DEVICE_TEST_BIN)

%.o: %.c
	$(CC) $(PLUGIN_CFLAGS) -c -o $@ $<

$(TARGET): $(OBJS)
	$(CC) -shared -o $@ $^ $(PLUGIN_LIBS)

$(TEST_BIN): test_tod_load.c
	$(CC) $(TEST_CFLAGS) -o $@ $< $(TEST_LIBS)

$(DEVICE_TEST_BIN): tod_device_test.c
	$(CC) $(TEST_CFLAGS) -o $@ $< $(TEST_LIBS)

test: $(TARGET) $(TEST_BIN)
	FP_TOD_DRIVERS_DIR=$(CURDIR) ./$(TEST_BIN)

clean:
	rm -f $(OBJS) $(TARGET) $(TEST_BIN) $(DEVICE_TEST_BIN)
