package io.github.mbanucu.screenstream.ui;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/**
 * One node of the accessibility tree, as plain data.
 *
 * <p>No Android type appears here on purpose: a snapshot can be built and every
 * encoder can run on a JVM with no device, which is what makes the serializers
 * testable. {@link UiService} is the only place that reads an
 * {@code AccessibilityNodeInfo} and copies what it needs into this model.
 *
 * <p>A password node's {@link #text} and {@link #desc} are empty, always. The
 * {@link #password} flag stays true so a consumer can tell that a field is there
 * without learning what it says. The redaction happens in the constructor, so
 * every encoder inherits it and a caller cannot construct an unredacted node.
 */
public final class UiNode {

    /** {@code "pkg:id/name"}, or {@code ""} when the view has no id. */
    public final String id;
    /** The view class, such as {@code android.widget.Button}. */
    public final String cls;
    /** The package that owns the view. */
    public final String pkg;
    /** Visible text, empty for a password node. */
    public final String text;
    /** Content description, empty for a password node. */
    public final String desc;
    /** Screen bounds as {@code [left, top, right, bottom]}. */
    public final int[] bounds;

    public final boolean password;
    public final boolean checkable;
    public final boolean checked;
    public final boolean clickable;
    public final boolean longClickable;
    public final boolean scrollable;
    public final boolean focusable;
    public final boolean enabled;
    public final boolean selected;
    public final boolean focused;
    public final boolean editable;

    /** The children in document order; never {@code null}. */
    public final List<UiNode> children;

    /**
     * Builds a node and applies redaction.
     *
     * <p>{@code bounds} is copied, and the children list is copied and made
     * unmodifiable, so a snapshot does not change under a consumer.
     */
    public UiNode(String id, String cls, String pkg, String text, String desc,
            int[] bounds, boolean password, boolean checkable, boolean checked,
            boolean clickable, boolean longClickable, boolean scrollable,
            boolean focusable, boolean enabled, boolean selected, boolean focused,
            boolean editable, List<UiNode> children) {
        this.id = clean(id);
        this.cls = clean(cls);
        this.pkg = clean(pkg);
        this.password = password;
        this.text = password ? "" : clean(text);
        this.desc = password ? "" : clean(desc);
        this.bounds = bounds == null ? new int[4] : bounds.clone();
        if (this.bounds.length != 4) {
            throw new IllegalArgumentException("bounds must be [left, top, right, bottom]");
        }
        this.checkable = checkable;
        this.checked = checked;
        this.clickable = clickable;
        this.longClickable = longClickable;
        this.scrollable = scrollable;
        this.focusable = focusable;
        this.enabled = enabled;
        this.selected = selected;
        this.focused = focused;
        this.editable = editable;
        List<UiNode> copy = new ArrayList<>();
        if (children != null) {
            for (UiNode child : children) {
                if (child != null) {
                    copy.add(child);
                }
            }
        }
        this.children = Collections.unmodifiableList(copy);
    }

    /** A builder for the common case: a tree assembled a field at a time. */
    public static Builder builder() {
        return new Builder();
    }

    private static String clean(String value) {
        return value == null ? "" : value;
    }

    public static final class Builder {
        private String id = "";
        private String cls = "";
        private String pkg = "";
        private String text = "";
        private String desc = "";
        private int[] bounds = new int[4];
        private boolean password;
        private boolean checkable;
        private boolean checked;
        private boolean clickable;
        private boolean longClickable;
        private boolean scrollable;
        private boolean focusable;
        private boolean enabled = true;
        private boolean selected;
        private boolean focused;
        private boolean editable;
        private final List<UiNode> children = new ArrayList<>();

        public Builder id(String value) {
            id = value;
            return this;
        }

        public Builder cls(String value) {
            cls = value;
            return this;
        }

        public Builder pkg(String value) {
            pkg = value;
            return this;
        }

        public Builder text(String value) {
            text = value;
            return this;
        }

        public Builder desc(String value) {
            desc = value;
            return this;
        }

        public Builder bounds(int left, int top, int right, int bottom) {
            bounds = new int[] {left, top, right, bottom};
            return this;
        }

        public Builder password(boolean value) {
            password = value;
            return this;
        }

        public Builder checkable(boolean value) {
            checkable = value;
            return this;
        }

        public Builder checked(boolean value) {
            checked = value;
            return this;
        }

        public Builder clickable(boolean value) {
            clickable = value;
            return this;
        }

        public Builder longClickable(boolean value) {
            longClickable = value;
            return this;
        }

        public Builder scrollable(boolean value) {
            scrollable = value;
            return this;
        }

        public Builder focusable(boolean value) {
            focusable = value;
            return this;
        }

        public Builder enabled(boolean value) {
            enabled = value;
            return this;
        }

        public Builder selected(boolean value) {
            selected = value;
            return this;
        }

        public Builder focused(boolean value) {
            focused = value;
            return this;
        }

        public Builder editable(boolean value) {
            editable = value;
            return this;
        }

        public Builder add(UiNode child) {
            if (child != null) {
                children.add(child);
            }
            return this;
        }

        public Builder children(List<UiNode> value) {
            children.clear();
            if (value != null) {
                children.addAll(value);
            }
            return this;
        }

        public UiNode build() {
            return new UiNode(id, cls, pkg, text, desc, bounds, password, checkable,
                    checked, clickable, longClickable, scrollable, focusable, enabled,
                    selected, focused, editable, children);
        }
    }
}
