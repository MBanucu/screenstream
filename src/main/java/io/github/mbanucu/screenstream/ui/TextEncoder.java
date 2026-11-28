package io.github.mbanucu.screenstream.ui;

/**
 * The human/grep/LLM view: one text per node, in document order.
 *
 * <p>A node contributes its {@code text}, or its {@code content-desc} when the
 * text is blank. Nodes with neither contribute nothing. There is no indentation
 * and no structural punctuation: this is for reading or grepping, not for
 * reconstructing the tree.
 *
 * <p>An embedded line break is replaced by a space so that one node remains one
 * line. A password node has neither text nor description and so contributes no
 * line.
 */
final class TextEncoder {

    private TextEncoder() {
    }

    static String encode(UiSnapshot snapshot) {
        StringBuilder text = new StringBuilder(1024);
        if (snapshot.root != null) {
            append(text, snapshot.root);
        }
        return text.toString();
    }

    private static void append(StringBuilder out, UiNode node) {
        String line = visible(node.text) ? node.text : node.desc;
        if (visible(line)) {
            out.append(line.replace('\r', ' ').replace('\n', ' ')).append('\n');
        }
        for (UiNode child : node.children) {
            append(out, child);
        }
    }

    private static boolean visible(String value) {
        return value != null && !value.trim().isEmpty();
    }
}
