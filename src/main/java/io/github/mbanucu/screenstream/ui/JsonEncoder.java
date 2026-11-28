package io.github.mbanucu.screenstream.ui;

/**
 * The versioned JSON tree: one object, stable field names, integer bounds.
 *
 * <pre>
 * {"v":1,"device_ns":...,"event_time_ms":...,"revision":41,"format":"json",
 *  "screen":[1080,2400],"rotation":0,"package":"org.example","window":"app",
 *  "root":{"id":"","class":"android.widget.FrameLayout","package":"org.example",
 *          "text":"","desc":"","bounds":[0,0,1080,2400],"password":false,
 *          "checkable":false,"checked":false,"clickable":false,
 *          "long_clickable":false,"scrollable":false,"focusable":false,
 *          "enabled":true,"selected":false,"focused":false,"editable":false,
 *          "children":[]}}
 * </pre>
 *
 * <p>{@code v} is part of the payload, so adding a field is additive for a
 * consumer that ignores what it does not know. Bounds are four integers, never a
 * string, and children are an array in document order.
 */
final class JsonEncoder {

    private JsonEncoder() {
    }

    static String encode(UiSnapshot snapshot) {
        StringBuilder json = new StringBuilder(4096);
        json.append('{');
        field(json, "v", 1, true);
        field(json, "device_ns", snapshot.device_ns, false);
        field(json, "event_time_ms", snapshot.event_time_ms, false);
        field(json, "revision", snapshot.revision, false);
        name(json, "format", false);
        string(json, "json");
        name(json, "screen", false);
        json.append('[').append(snapshot.screen[0]).append(',')
                .append(snapshot.screen[1]).append(']');
        field(json, "rotation", snapshot.rotation, false);
        name(json, "package", false);
        string(json, snapshot.pkg);
        name(json, "window", false);
        string(json, snapshot.window);
        name(json, "root", false);
        node(json, snapshot.root);
        json.append('}');
        return json.toString();
    }

    private static void node(StringBuilder json, UiNode node) {
        if (node == null) {
            json.append("null");
            return;
        }
        json.append('{');
        name(json, "id", true);
        string(json, node.id);
        name(json, "class", false);
        string(json, node.cls);
        name(json, "package", false);
        string(json, node.pkg);
        name(json, "text", false);
        string(json, node.text);
        name(json, "desc", false);
        string(json, node.desc);
        name(json, "bounds", false);
        json.append('[').append(node.bounds[0]).append(',')
                .append(node.bounds[1]).append(',')
                .append(node.bounds[2]).append(',')
                .append(node.bounds[3]).append(']');
        field(json, "password", node.password, false);
        field(json, "checkable", node.checkable, false);
        field(json, "checked", node.checked, false);
        field(json, "clickable", node.clickable, false);
        field(json, "long_clickable", node.longClickable, false);
        field(json, "scrollable", node.scrollable, false);
        field(json, "focusable", node.focusable, false);
        field(json, "enabled", node.enabled, false);
        field(json, "selected", node.selected, false);
        field(json, "focused", node.focused, false);
        field(json, "editable", node.editable, false);
        name(json, "children", false);
        json.append('[');
        for (int i = 0; i < node.children.size(); i++) {
            if (i > 0) {
                json.append(',');
            }
            node(json, node.children.get(i));
        }
        json.append(']');
        json.append('}');
    }

    private static void field(StringBuilder json, String name, long value, boolean first) {
        name(json, name, first);
        json.append(value);
    }

    private static void field(StringBuilder json, String name, boolean value, boolean first) {
        name(json, name, first);
        json.append(value ? "true" : "false");
    }

    private static void name(StringBuilder json, String name, boolean first) {
        if (!first) {
            json.append(',');
        }
        string(json, name);
        json.append(':');
    }

    /** A JSON string, with the quote, backslash and every control character escaped. */
    static void string(StringBuilder json, String value) {
        json.append('"');
        String text = value == null ? "" : value;
        for (int i = 0; i < text.length(); i++) {
            char c = text.charAt(i);
            switch (c) {
                case '"':
                    json.append("\\\"");
                    break;
                case '\\':
                    json.append("\\\\");
                    break;
                case '\b':
                    json.append("\\b");
                    break;
                case '\f':
                    json.append("\\f");
                    break;
                case '\n':
                    json.append("\\n");
                    break;
                case '\r':
                    json.append("\\r");
                    break;
                case '\t':
                    json.append("\\t");
                    break;
                default:
                    if (c < 0x20) {
                        json.append(String.format("\\u%04x", (int) c));
                    } else {
                        json.append(c);
                    }
            }
        }
        json.append('"');
    }
}
