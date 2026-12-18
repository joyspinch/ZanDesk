package dev.zan.zandesk;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.ClipData;
import android.content.ClipboardManager;
import android.content.Context;
import android.content.res.Configuration;
import android.os.Build;
import android.os.PersistableBundle;
import android.text.InputFilter;
import android.text.InputType;
import android.text.method.PasswordTransformationMethod;
import android.util.TypedValue;
import android.view.ContextThemeWrapper;
import android.view.Gravity;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.LinearLayout;

public final class DeskAndroidEditor {
    // Android's HTTPS stack validates the server chain against the platform trust store.
    // One outstanding request, consumed on Zan's app thread without blocking the UI.
    private static volatile String syncReply;
    private static volatile int syncTicket;

    public static synchronized void sync(int ticket, String url, String body, String token) {
        syncTicket = ticket;
        syncReply = null;
        new Thread(() -> {
            String reply = "000";
            javax.net.ssl.HttpsURLConnection conn = null;
            try {
                conn = (javax.net.ssl.HttpsURLConnection) new java.net.URL(url).openConnection();
                conn.setInstanceFollowRedirects(false);
                conn.setConnectTimeout(10000);
                conn.setReadTimeout(10000);
                conn.setDoOutput(true);
                conn.setRequestMethod("POST");
                conn.setRequestProperty("Content-Type", "application/json");
                if (!token.isEmpty()) conn.setRequestProperty("Authorization", "Bearer " + token);
                byte[] data = body.getBytes(java.nio.charset.StandardCharsets.UTF_8);
                conn.setFixedLengthStreamingMode(data.length);
                try (java.io.OutputStream out = conn.getOutputStream()) { out.write(data); }
                int status = conn.getResponseCode();
                if (status == 200) {
                    try (java.io.InputStream in = conn.getInputStream()) {
                        java.io.ByteArrayOutputStream bytes = new java.io.ByteArrayOutputStream();
                        byte[] chunk = new byte[4096];
                        int n;
                        while ((n = in.read(chunk)) >= 0) {
                            if (bytes.size() + n > 98304) throw new java.io.IOException();
                            bytes.write(chunk, 0, n);
                        }
                        reply = "200" + bytes.toString("UTF-8");
                    }
                } else { reply = Integer.toString(status); }
            } catch (Exception ignored) {
                // Neither request data nor headers belong in logs.
            } finally {
                if (conn != null) conn.disconnect();
                synchronized (DeskAndroidEditor.class) {
                    if (ticket == syncTicket) syncReply = reply;
                }
            }
        }, "ZanDeskSync").start();
    }

    public static synchronized String takeSync(int ticket) {
        if (ticket != syncTicket) return "000";
        String result = syncReply;
        syncReply = null;
        return result;
    }

    private static AlertDialog activeDialog;
    private static int activeTicket;
    private static native void complete(int ticket, String value);

    public static void dismiss(Activity activity, int ticket) {
        activity.runOnUiThread(() -> {
            if (activeDialog != null && activeTicket == ticket) {
                hideKeyboard(activeDialog.getCurrentFocus());
                activeDialog.dismiss();
            }
        });
    }

    private static void hideKeyboard(View field) {
        if (field == null) return;
        InputMethodManager ime = (InputMethodManager) field.getContext().getSystemService(Context.INPUT_METHOD_SERVICE);
        if (ime != null && field.getWindowToken() != null) {
            ime.hideSoftInputFromWindow(field.getWindowToken(), 0);
        }
    }

    public static void copySensitive(Activity activity, String value) {
        ClipboardManager clipboard = (ClipboardManager) activity.getSystemService(Context.CLIPBOARD_SERVICE);
        ClipData clip = ClipData.newPlainText("控制密码", value);
        if (Build.VERSION.SDK_INT >= 24) {
            PersistableBundle extras = new PersistableBundle();
            extras.putBoolean("android.content.extra.IS_SENSITIVE", true);
            clip.getDescription().setExtras(extras);
        }
        clipboard.setPrimaryClip(clip);
    }

    public static void show(final Activity activity, final String title,
                            final String value, final int keyboard, final int ticket) {
        activity.runOnUiThread(new Runnable() {
            @Override public void run() {
                if (activity.isFinishing() || activity.isDestroyed()) {
                    complete(ticket, null);
                    return;
                }
                int nightMode = activity.getResources().getConfiguration().uiMode
                        & Configuration.UI_MODE_NIGHT_MASK;
                int theme = nightMode == Configuration.UI_MODE_NIGHT_YES
                        ? android.R.style.Theme_Material_Dialog_Alert
                        : android.R.style.Theme_Material_Light_Dialog_Alert;
                Context dialogContext = new ContextThemeWrapper(activity, theme);
                boolean numeric = (keyboard & InputType.TYPE_MASK_CLASS) == InputType.TYPE_CLASS_NUMBER;
                final boolean secret = numeric ? (keyboard & InputType.TYPE_MASK_VARIATION)
                        == InputType.TYPE_NUMBER_VARIATION_PASSWORD : (keyboard & InputType.TYPE_MASK_VARIATION)
                        == InputType.TYPE_TEXT_VARIATION_PASSWORD;
                boolean remoteText = keyboard == InputType.TYPE_CLASS_TEXT;
                boolean privateInput = secret || remoteText;
                final EditText field = new EditText(dialogContext) {
                    @Override public boolean onTextContextMenuItem(int id) {
                        if (secret && (id == android.R.id.copy || id == android.R.id.cut
                                || id == android.R.id.shareText)) return true;
                        return super.onTextContextMenuItem(id);
                    }
                };
                field.setSingleLine(true);
                if (numeric) {
                    // 保留粘贴的分隔符，交给主界面做完整的位数校验。
                    field.setRawInputType(keyboard);
                } else {
                    field.setInputType(keyboard);
                }
                int imeOptions = EditorInfo.IME_ACTION_DONE | EditorInfo.IME_FLAG_NO_EXTRACT_UI;
                if (!remoteText) imeOptions |= EditorInfo.IME_FLAG_FORCE_ASCII;
                if (secret) field.setTransformationMethod(PasswordTransformationMethod.getInstance());
                if (remoteText) field.setFilters(new InputFilter[] { new InputFilter.LengthFilter(1000) });
                if (privateInput) {
                    imeOptions |= EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING;
                    field.setSaveEnabled(false);
                    if (Build.VERSION.SDK_INT >= 26) {
                        field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
                    }
                }
                field.setImeOptions(imeOptions);
                field.setText(value);
                field.setSelectAllOnFocus(true);

                LinearLayout content = new LinearLayout(dialogContext);
                content.setOrientation(LinearLayout.VERTICAL);
                int inset = Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP,
                        24, activity.getResources().getDisplayMetrics()));
                content.setPadding(inset, 0, inset, 0);
                content.addView(field, new LinearLayout.LayoutParams(-1, -2));
                if (secret) {
                    CheckBox reveal = new CheckBox(dialogContext);
                    reveal.setText(numeric ? "显示控制密码" : "显示账号密码");
                    reveal.setOnCheckedChangeListener((button, checked) -> {
                        int cursor = Math.max(0, field.getSelectionEnd());
                        field.setTransformationMethod(checked ? null : PasswordTransformationMethod.getInstance());
                        field.setSelection(cursor);
                    });
                    content.addView(reveal);
                }

                final AlertDialog dialog = new AlertDialog.Builder(activity, theme)
                        .setTitle(title)
                        .setView(content)
                        .setNegativeButton("取消", null)
                        .setPositiveButton(remoteText ? "完成编辑" : "确定", null)
                        .create();
                dialog.setOnDismissListener(ignored -> {
                    clearEditor(dialog, field);
                    complete(ticket, null);
                });
                field.setOnEditorActionListener((editor, action, event) -> {
                    if (action != EditorInfo.IME_ACTION_DONE) return false;
                    dialog.getButton(AlertDialog.BUTTON_POSITIVE).performClick();
                    return true;
                });
                field.requestFocus();
                Window window = dialog.getWindow();
                if (window != null) {
                    if (secret) window.addFlags(WindowManager.LayoutParams.FLAG_SECURE);
                    if (remoteText) window.setGravity(Gravity.BOTTOM);
                    window.setSoftInputMode(WindowManager.LayoutParams.SOFT_INPUT_STATE_ALWAYS_VISIBLE
                            | WindowManager.LayoutParams.SOFT_INPUT_ADJUST_RESIZE);
                }
                try {
                    dialog.show();
                } catch (WindowManager.BadTokenException ignored) {
                    clearEditor(dialog, field);
                    complete(ticket, null);
                    return;
                }
                activeDialog = dialog;
                activeTicket = ticket;
                dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(button -> {
                    dialog.setOnDismissListener(null);
                    String text = field.getText().toString();
                    hideKeyboard(field);
                    clearEditor(dialog, field);
                    dialog.dismiss();
                    complete(ticket, text);
                });
            }
        });
    }

    private static void clearEditor(AlertDialog dialog, EditText field) {
        field.setText("");
        if (activeDialog == dialog) {
            activeDialog = null;
            activeTicket = 0;
        }
    }
}
