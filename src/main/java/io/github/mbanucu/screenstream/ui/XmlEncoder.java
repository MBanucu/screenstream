package io.github.mbanucu.screenstream.ui;

/**
 * The {@code uiautomator} {@code hierarchy}/{@code node} document.
 *
 * <p>One node per line, with the attributes in uiautomator's names and order:
 * {@code index}, {@code text}, {@code resource-id}, {@code class},
 * {@code package}, {@code content-desc}, {@code checkable}, {@code checked},
 * {@code clickable}, {@code enabled}, {@code focusable}, {@code focused},
 * {@code scrollable}, {@code long-clickable}, {@code password}, {@code selected}
 * and {@code bounds} as {@code [left,top][right,bottom]}. The existing proxy
 * consumer reads this document unchanged.
 *
 * <p>XML has no envelope: {@code device_ns} and {@code revision} are in the JSON
 * rendering. All three renderings still come from one snapshot.
 */
final class XmlEncoder {

    private XmlEncoder() {
    }

    static String encode(UiSnapshot snapshot) {
        StringBuilder xml = new StringBuilder(4096);
        xml.append("<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>")
                .append("<hierarchy rotation=\"").append(snapshot.rotation).append("\">\n");
        if (snapshot.root != null) {
            append(xml, snapshot.root, 0);
        }
        xml.append("</hierarchy>\n");
        return xml.toString();
    }

    /**
     * One node's opening tag, as the dump would spell it.
     *
     * <p>A selector's {@code xml=} matcher is a fragment of a dump line in the
     * capture app; the read-side model has no raw dump, so the matcher is run
     * against this line instead. The attributes and their escaping are the
     * encoder's, so a fragment such as {@code class="android.widget.EditText"}
     * means the same thing on both sides.
     */
    static String nodeLine(UiNode node, int index) {
        StringBuilder line = new StringBuilder(256).append("<node");
        attributes(line, node, index);
        return line.append(" />").toString();
    }

    private static void append(StringBuilder xml, UiNode node, int index) {
        xml.append("  <node");
        attributes(xml, node, index);
        if (node.children.isEmpty()) {
            xml.append(" />\n");
            return;
        }
        xml.append(">\n");
        for (int i = 0; i < node.children.size(); i++) {
            append(xml, node.children.get(i), i);
        }
        xml.append("  </node>\n");
    }

    private static void attributes(StringBuilder xml, UiNode node, int index) {
        attr(xml, "index", Integer.toString(index));
        attr(xml, "text", node.text);
        attr(xml, "resource-id", node.id);
        attr(xml, "class", node.cls);
        attr(xml, "package", node.pkg);
        attr(xml, "content-desc", node.desc);
        flag(xml, "checkable", node.checkable);
        flag(xml, "checked", node.checked);
        flag(xml, "clickable", node.clickable);
        flag(xml, "enabled", node.enabled);
        flag(xml, "focusable", node.focusable);
        flag(xml, "focused", node.focused);
        flag(xml, "scrollable", node.scrollable);
        flag(xml, "long-clickable", node.longClickable);
        flag(xml, "password", node.password);
        flag(xml, "selected", node.selected);
        attr(xml, "bounds", "[" + node.bounds[0] + "," + node.bounds[1] + "]"
                + "[" + node.bounds[2] + "," + node.bounds[3] + "]");
    }

    private static void attr(StringBuilder xml, String name, String value) {
        xml.append(' ').append(name).append("=\"");
        escape(xml, value);
        xml.append('"');
    }

    private static void flag(StringBuilder xml, String name, boolean value) {
        attr(xml, name, value ? "true" : "false");
    }

    /**
     * Attribute-safe, and text-safe when the same routine is reused.
     *
     * <p>A quote in a label would end the attribute, {@code &} or {@code <}
     * would end the document, and a raw newline or tab in an attribute is
     * normalised by the parser. They become entities, so the value reads back
     * exactly.
     */
    private static void escape(StringBuilder xml, String value) {
        for (int i = 0; i < value.length(); i++) {
            char c = value.charAt(i);
            switch (c) {
                case '&':
                    xml.append("&amp;");
                    break;
                case '<':
                    xml.append("&lt;");
                    break;
                case '>':
                    xml.append("&gt;");
                    break;
                case '"':
                    xml.append("&quot;");
                    break;
                case '\'':
                    xml.append("&apos;");
                    break;
                case '\n':
                    xml.append("&#10;");
                    break;
                case '\r':
                    xml.append("&#13;");
                    break;
                case '\t':
                    xml.append("&#9;");
                    break;
                default:
                    xml.append(c);
            }
        }
    }
}
