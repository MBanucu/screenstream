package io.github.mbanucu.screenstream.ui;

import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;

/**
 * Builds one small tree, encodes it three ways and writes the three files.
 *
 * <p>This is the Java half of {@code test/test_ui.py}: the Python test parses
 * the files back and compares the same tree across formats, including a password
 * node that must be empty everywhere. It is a plain {@code main}, not JUnit, so
 * it runs with the JDK the build already needs and nothing else.
 *
 * <p>Usage: {@code java ... UiEncoderProbe <output-directory>}.
 */
public final class UiEncoderProbe {

    private UiEncoderProbe() {
    }

    public static void main(String[] args) throws IOException {
        if (args.length != 1) {
            throw new IllegalArgumentException("usage: UiEncoderProbe <output-directory>");
        }
        Path out = Paths.get(args[0]);
        Files.createDirectories(out);

        UiNode pin = UiNode.builder()
                .id("com.example:id/pin")
                .cls("android.widget.EditText")
                .pkg("com.example")
                .text("hunter2")
                .desc("secret description")
                .bounds(40, 1000, 1040, 1100)
                .password(true)
                .editable(true)
                .focusable(true)
                .build();
        UiNode title = UiNode.builder()
                .id("com.example:id/title")
                .cls("android.widget.TextView")
                .pkg("com.example")
                .text("Tom & Jerry <3 \"quoted\" 'single'")
                .bounds(0, 0, 1080, 120)
                .build();
        UiNode search = UiNode.builder()
                .id("com.example:id/search")
                .cls("android.widget.Button")
                .pkg("com.example")
                .desc("Search")
                .bounds(0, 120, 540, 240)
                .clickable(true)
                .focusable(true)
                .build();
        UiNode multiline = UiNode.builder()
                .id("com.example:id/note")
                .cls("android.widget.TextView")
                .pkg("com.example")
                .text("line one\nline two\tend")
                .bounds(0, 240, 1080, 360)
                .build();
        UiNode check = UiNode.builder()
                .id("com.example:id/remember")
                .cls("android.widget.CheckBox")
                .pkg("com.example")
                .text("Remember")
                .bounds(0, 360, 1080, 480)
                .checkable(true)
                .checked(true)
                .selected(true)
                .build();
        UiNode blank = UiNode.builder()
                .id("com.example:id/spacer")
                .cls("android.view.View")
                .pkg("com.example")
                .bounds(0, 480, 1080, 600)
                .build();
        UiNode page = UiNode.builder()
                .cls("android.widget.LinearLayout")
                .pkg("com.example")
                .bounds(0, 0, 1080, 1200)
                .add(title)
                .add(search)
                .add(multiline)
                .add(check)
                .add(blank)
                .add(pin)
                .build();
        UiNode root = UiNode.builder()
                .cls("android.widget.FrameLayout")
                .pkg("com.example")
                .bounds(0, 0, 1080, 2400)
                .add(page)
                .build();

        UiSnapshot snapshot = new UiSnapshot(
                97123456789012L, 97123456L, 41L, new int[] {1080, 2400}, 1,
                "com.example", "app", root);

        check(pin.text.isEmpty(), "password text was not redacted");
        check(pin.desc.isEmpty(), "password description was not redacted");
        check(pin.password, "password flag was not kept");

        String xml = XmlEncoder.encode(snapshot);
        String json = JsonEncoder.encode(snapshot);
        String text = TextEncoder.encode(snapshot);

        check(xml.contains("<hierarchy rotation=\"1\">"), "xml rotation missing");
        check(xml.contains("password=\"true\""), "xml password flag missing");
        check(xml.contains("Tom &amp; Jerry &lt;3 &quot;quoted&quot; &apos;single&apos;"),
                "xml did not escape the title");
        check(json.contains("\"revision\":41"), "json revision missing");
        check(json.contains("\"device_ns\":97123456789012"), "json device_ns missing");
        check(json.contains("\"format\":\"json\""), "json format missing");
        // The id is the field a String-returning getter used to capture; it must
        // reach the bytes as the resource id, not as a gesture result.
        check(xml.contains("resource-id=\"com.example:id/title\""),
                "xml dropped the resource id");
        check(json.contains("\"id\":\"com.example:id/title\""),
                "json dropped the resource id");
        check(!text.contains("hunter2"), "text rendered a password");
        check(!text.contains("secret description"), "text rendered a password description");
        check(text.equals("Tom & Jerry <3 \"quoted\" 'single'\nSearch\n"
                        + "line one line two\tend\nRemember\n"),
                "text order or blank-node handling changed");

        Files.write(out.resolve("snapshot.xml"), xml.getBytes(StandardCharsets.UTF_8));
        Files.write(out.resolve("snapshot.json"), json.getBytes(StandardCharsets.UTF_8));
        Files.write(out.resolve("snapshot.txt"), text.getBytes(StandardCharsets.UTF_8));
        Files.write(out.resolve("meta.txt"),
                ("revision=41\ndevice_ns=97123456789012\nevent_time_ms=97123456\n"
                        + "screen=1080,2400\nrotation=1\npackage=com.example\n"
                        + "window=app\n").getBytes(StandardCharsets.UTF_8));

        System.out.println("ui encoders: " + xml.length() + " xml, " + json.length()
                + " json, " + text.length() + " text bytes; password redacted");
    }

    private static void check(boolean condition, String message) {
        if (!condition) {
            throw new AssertionError(message);
        }
    }
}
