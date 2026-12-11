/* SPDX-License-Identifier: LGPL-2.1-or-later */
#include <fprint.h>
#include <stdio.h>
#include <string.h>

static void
on_finger_status_notify(FpDevice *dev, GParamSpec *pspec G_GNUC_UNUSED, gpointer user_data G_GNUC_UNUSED)
{
  FpFingerStatusFlags status = fp_device_get_finger_status(dev);
  if (status & FP_FINGER_STATUS_NEEDED)
    printf("  [SENSOR] Please tap/press your finger on the power-button sensor...\n");
  else if (status & FP_FINGER_STATUS_PRESENT)
    printf("  [SENSOR] Finger detected; lift finger when ready.\n");
}

static void
on_enroll_progress(FpDevice *dev,
                   gint      completed_stages,
                   FpPrint  *print G_GNUC_UNUSED,
                   gpointer  user_data G_GNUC_UNUSED,
                   GError   *error)
{
  gint total = fp_device_get_nr_enroll_stages(dev);
  if (error)
    printf("  [ENROLL] Retry needed at stage %d/%d: %s\n",
           completed_stages, total, error->message);
  else
    printf("  [ENROLL] Stage %d/%d completed\n", completed_stages, total);
}

static void
on_match_cb(FpDevice *dev G_GNUC_UNUSED,
            FpPrint  *match,
            FpPrint  *print G_GNUC_UNUSED,
            gpointer  user_data G_GNUC_UNUSED,
            GError   *error)
{
  if (error)
    printf("  [VERIFY] Retry/error during scan: %s\n", error->message);
  else if (match)
    printf("  [VERIFY] Callback: MATCHED enrolled print!\n");
  else
    printf("  [VERIFY] Callback: NO MATCH.\n");
}

static FpDevice *
find_goodixtls511(FpContext *ctx)
{
  fp_context_enumerate(ctx);
  GPtrArray *devices = fp_context_get_devices(ctx);
  if (!devices)
    return NULL;

  for (guint i = 0; i < devices->len; i++)
    {
      FpDevice *dev = g_ptr_array_index(devices, i);
      if (g_strcmp0(fp_device_get_driver(dev), "goodixtls511") == 0)
        return g_object_ref(dev);
    }
  return NULL;
}

typedef struct
{
  GMainLoop    *loop;
  GCancellable *cancellable;
  gint64        cancel_us;
  gboolean      done;
  gboolean      ok;
} CancelCtx;

static gboolean
trigger_cancel_cb(gpointer user_data)
{
  CancelCtx *c = user_data;
  c->cancel_us = g_get_monotonic_time();
  printf("  [CANCEL] Calling g_cancellable_cancel()...\n");
  g_cancellable_cancel(c->cancellable);
  return G_SOURCE_REMOVE;
}

static gboolean
watchdog_timeout_cb(gpointer user_data)
{
  CancelCtx *c = user_data;
  fprintf(stderr, "  [CANCEL] ERROR: Watchdog timed out waiting for cancellation!\n");
  c->ok = FALSE;
  g_main_loop_quit(c->loop);
  return G_SOURCE_REMOVE;
}

static void
on_verify_async_done(GObject *src, GAsyncResult *res, gpointer user_data)
{
  CancelCtx *c = user_data;
  gboolean matched = FALSE;
  GError *verr = NULL;
  gboolean vres = fp_device_verify_finish(FP_DEVICE(src), res, &matched, NULL, &verr);
  gint64 elapsed_ms = c->cancel_us ? (g_get_monotonic_time() - c->cancel_us) / 1000 : -1;
  c->done = TRUE;

  if (!vres && verr && g_error_matches(verr, G_IO_ERROR, G_IO_ERROR_CANCELLED))
    {
      printf("  [CANCEL] fp_device_verify_finish returned G_IO_ERROR_CANCELLED in %lld ms\n",
             (long long)elapsed_ms);
      c->ok = TRUE;
    }
  else
    {
      fprintf(stderr, "  [CANCEL] ERROR: expected G_IO_ERROR_CANCELLED, got vres=%d err=%s\n",
              vres, verr ? verr->message : "none");
      c->ok = FALSE;
    }
  g_clear_error(&verr);
  g_main_loop_quit(c->loop);
}

int
main(int argc, char **argv)
{
  const char *mode = (argc >= 2) ? argv[1] : "open";
  setvbuf(stdout, NULL, _IONBF, 0);
  setvbuf(stderr, NULL, _IONBF, 0);

  if (g_strcmp0(mode, "open") != 0 &&
      g_strcmp0(mode, "enroll") != 0 &&
      g_strcmp0(mode, "verify") != 0 &&
      g_strcmp0(mode, "cancel") != 0)
    {
      fprintf(stderr, "Usage: %s [open|enroll|verify|cancel]\n", argv[0]);
      return 2;
    }

  g_autofree gchar *exe_dir = g_path_get_dirname(argv[0]);
  g_autofree gchar *print_path = g_build_filename(exe_dir, "test_print.bin", NULL);

  printf("=== tod_device_test mode=%s ===\n", mode);
  printf("FP_TOD_DRIVERS_DIR=%s\n", g_getenv("FP_TOD_DRIVERS_DIR"));

  g_autoptr(FpContext) ctx = fp_context_new();
  g_autoptr(FpDevice) dev = find_goodixtls511(ctx);
  if (!dev)
    {
      fprintf(stderr, "ERROR: goodixtls511 device not enumerated.\n");
      return 1;
    }

  printf("Found device: driver=%s name=%s id=%s stages=%d\n",
         fp_device_get_driver(dev),
         fp_device_get_name(dev),
         fp_device_get_device_id(dev),
         fp_device_get_nr_enroll_stages(dev));

  g_signal_connect(dev, "notify::finger-status", G_CALLBACK(on_finger_status_notify), NULL);

  g_autoptr(GError) err = NULL;
  if (!fp_device_open_sync(dev, NULL, &err))
    {
      fprintf(stderr, "ERROR: fp_device_open_sync failed: %s\n", err ? err->message : "unknown");
      return 1;
    }
  printf("fp_device_open_sync: SUCCESS\n");

  int exit_code = 0;

  if (g_strcmp0(mode, "enroll") == 0)
    {
      g_autoptr(FpPrint) tmpl = fp_print_new(dev);
      const gchar *user = g_getenv("SUDO_USER");
      fp_print_set_finger(tmpl, FP_FINGER_RIGHT_INDEX);
      fp_print_set_username(tmpl, (user && *user) ? user : "testuser");

      printf("Starting enrollment (%d stages)...\n", fp_device_get_nr_enroll_stages(dev));
      g_autoptr(FpPrint) enrolled = fp_device_enroll_sync(
          dev, tmpl, NULL, on_enroll_progress, NULL, &err);
      if (!enrolled)
        {
          fprintf(stderr, "ERROR: fp_device_enroll_sync failed: %s\n",
                  err ? err->message : "unknown");
          exit_code = 1;
        }
      else
        {
          g_autofree guchar *data = NULL;
          gsize len = 0;
          if (!fp_print_serialize(enrolled, &data, &len, &err))
            {
              fprintf(stderr, "ERROR: fp_print_serialize failed: %s\n",
                      err ? err->message : "unknown");
              exit_code = 1;
            }
          else if (!g_file_set_contents(print_path, (const gchar *)data, (gssize)len, &err))
            {
              fprintf(stderr, "ERROR: failed writing %s: %s\n",
                      print_path, err ? err->message : "unknown");
              exit_code = 1;
            }
          else
            {
              printf("SUCCESS: Enrolled and saved serialized FpPrint (%zu bytes) to %s\n",
                     (size_t)len, print_path);
            }
        }
    }
  else if (g_strcmp0(mode, "verify") == 0)
    {
      g_autofree gchar *raw = NULL;
      gsize raw_len = 0;
      if (!g_file_get_contents(print_path, &raw, &raw_len, &err))
        {
          fprintf(stderr, "ERROR: could not read %s (run enroll first): %s\n",
                  print_path, err ? err->message : "unknown");
          exit_code = 1;
        }
      else
        {
          g_autoptr(FpPrint) enrolled = fp_print_deserialize((const guchar *)raw, raw_len, &err);
          if (!enrolled)
            {
              fprintf(stderr, "ERROR: fp_print_deserialize failed: %s\n",
                      err ? err->message : "unknown");
              exit_code = 1;
            }
          else
            {
              gboolean matched = FALSE;
              printf("Loaded %s (%zu bytes). Starting verify...\n",
                     print_path, (size_t)raw_len);
              if (!fp_device_verify_sync(dev, enrolled, NULL, on_match_cb, NULL,
                                         &matched, NULL, &err))
                {
                  fprintf(stderr, "ERROR: fp_device_verify_sync failed: %s\n",
                          err ? err->message : "unknown");
                  exit_code = 1;
                }
              else
                {
                  printf("RESULT: %s\n", matched ? "MATCH" : "NO MATCH");
                }
            }
        }
    }
  else if (g_strcmp0(mode, "cancel") == 0)
    {
      g_autoptr(FpPrint) enrolled = NULL;
      g_autofree gchar *raw = NULL;
      gsize raw_len = 0;

      if (g_file_get_contents(print_path, &raw, &raw_len, NULL))
        {
          enrolled = fp_print_deserialize((const guchar *)raw, raw_len, &err);
          if (!enrolled)
            {
              fprintf(stderr, "ERROR: fp_print_deserialize failed: %s\n",
                      err ? err->message : "unknown");
              exit_code = 1;
            }
        }
      else
        {
          enrolled = fp_print_new(dev);
          fp_print_set_finger(enrolled, FP_FINGER_RIGHT_INDEX);
          fp_print_set_username(enrolled, "testuser");
        }

      if (enrolled)
        {
          const guint delays_s[2] = { 2, 1 };
          for (int cycle = 0; cycle < 2; cycle++)
            {
              g_autoptr(GMainLoop) loop = g_main_loop_new(NULL, FALSE);
              g_autoptr(GCancellable) canc = g_cancellable_new();
              CancelCtx cctx = {
                .loop = loop,
                .cancellable = canc,
                .cancel_us = 0,
                .done = FALSE,
                .ok = FALSE,
              };

              printf("Starting cancel cycle #%d (cancel after %us, do NOT touch sensor)...\n",
                     cycle + 1, delays_s[cycle]);
              guint tid = g_timeout_add_seconds(delays_s[cycle], trigger_cancel_cb, &cctx);
              guint wid = g_timeout_add_seconds(delays_s[cycle] + 8, watchdog_timeout_cb, &cctx);

              fp_device_verify(dev, enrolled, canc, on_match_cb, NULL, NULL,
                               on_verify_async_done, &cctx);
              g_main_loop_run(loop);

              if (cctx.done)
                {
                  g_source_remove(wid);
                }
              else
                {
                  g_source_remove(tid);
                  exit_code = 1;
                  break;
                }
              if (!cctx.ok)
                {
                  exit_code = 1;
                  break;
                }
            }
          if (exit_code == 0)
            printf("RESULT: CANCEL PASS (both back-to-back cycles cancelled cleanly)\n");
        }
    }

  g_clear_error(&err);
  if (!fp_device_close_sync(dev, NULL, &err))
    {
      fprintf(stderr, "ERROR: fp_device_close_sync failed: %s\n", err ? err->message : "unknown");
      exit_code = 1;
    }
  else
    {
      printf("fp_device_close_sync: SUCCESS\n");
    }

  return exit_code;
}
