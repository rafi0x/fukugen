// Cinnamon side of the shared extension code. build-cinnamon.sh puts this file in front of extension.js (without its
// imports), so it provides every name the GNOME code uses. Cinnamon menu items are not actors: rows are plain boxes.
const {Cinnamon: Shell, Clutter, Gio, GLib, Meta, St} = imports.gi;
const Applet = imports.ui.applet;
const CinnamonMenu = imports.ui.popupMenu;

let applet = null;
const Extension = class {};
const Main = {
    panel: {addToStatusArea() {}},
    notify: (title, text) => imports.ui.main.notify(title, text),
};

const Animation = {
    Spinner: class {        // Cinnamon has no spinner: the button label already says "Saving..."
        constructor() {
            const actor = new St.Bin({visible: false});
            actor.play = actor.stop = () => {};
            return actor;
        }
    },
};

const PopupMenu = {
    PopupBaseMenuItem: class {
        constructor() {
            return new St.BoxLayout({style_class: 'popup-menu-item'});
        }
    },
    PopupSeparatorMenuItem: CinnamonMenu.PopupSeparatorMenuItem,
    PopupSwitchMenuItem: CinnamonMenu.PopupSwitchMenuItem,
};

const PanelMenu = {
    Button: class {
        constructor() {
            const menu = applet.menu;
            this.menu = {
                addMenuItem: item => item instanceof St.Widget ? menu.addActor(item) : menu.addMenuItem(item),
                connect: (signal, cb) => menu.connect(signal, cb),
                close: () => menu.close(),
                get isOpen() { return menu.isOpen; },
            };
        }

        add_child(icon) {
            this._icon = icon;
            applet.actor.add_child(icon);
            applet.resizeIcon = () => icon.set_icon_size(applet.getPanelIconSize(St.IconType.SYMBOLIC));
        }

        destroy() {
            this._icon.destroy();
            applet.menu.destroy();
        }
    },
};

class FukugenApplet extends Applet.Applet {
    _init(dir, orientation, panelHeight, instanceId) {
        super._init(orientation, panelHeight, instanceId);
        applet = this;
        this.setAllowedLayout(Applet.AllowedLayout.BOTH);
        this.set_applet_tooltip('Fukugen');
        this._menuManager = new CinnamonMenu.PopupMenuManager(this);
        this.menu = new Applet.AppletPopupMenu(this, orientation);
        this._menuManager.addMenu(this.menu);
        this.extension = new FukugenExtension();
        this.extension.dir = dir;
        this.extension.enable();
        this.extension._badge?.set_alignment(St.Align.MIDDLE, St.Align.MIDDLE);   // St.Bin has other align values here
    }

    on_applet_added_to_panel() {
        this.resizeIcon?.();
    }

    on_panel_icon_size_changed() {
        this.resizeIcon?.();
    }

    on_applet_clicked() {
        this.menu.toggle();
    }

    on_applet_removed_from_panel() {
        this.extension.disable();
    }
}

function main(metadata, orientation, panelHeight, instanceId) {
    return new FukugenApplet(Gio.File.new_for_path(metadata.path), orientation, panelHeight, instanceId);
}

