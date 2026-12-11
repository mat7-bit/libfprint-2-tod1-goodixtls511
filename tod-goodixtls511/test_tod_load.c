/* SPDX-License-Identifier: LGPL-2.1-or-later */
#include <fprint.h>
#include <stdio.h>

int
main(void)
{
  g_autoptr(FpContext) ctx = fp_context_new();
  fp_context_enumerate(ctx);
  GPtrArray *devices = fp_context_get_devices(ctx);

  printf("FP_TOD_DRIVERS_DIR=%s\n", g_getenv("FP_TOD_DRIVERS_DIR"));
  printf("Enumerated %u device(s):\n", devices ? devices->len : 0);

  if (devices)
    {
      for (guint i = 0; i < devices->len; i++)
        {
          FpDevice *dev = g_ptr_array_index(devices, i);
          printf("  [%u] driver=%s name=%s id=%s\n",
                 i,
                 fp_device_get_driver(dev),
                 fp_device_get_name(dev),
                 fp_device_get_device_id(dev));
        }
    }

  return 0;
}
