// Reopens the terminals listed in vscode-resume.txt, which the fukugen service writes when it restores a session.
// Safe commands (Claude Code, dev servers) run again; any other command is typed but waits for Enter.
const vscode = require('vscode');
const fs = require('fs');
const os = require('os');
const path = require('path');

const STATE = process.env.FUKUGEN_STATE || path.join(os.homedir(), '.local/state/fukugen');
const FILE = path.join(STATE, 'vscode-resume.txt');
const MAX_AGE = 10 * 60 * 1000;     // a window opened long after the restore must not bring back old terminals
const sleep = ms => new Promise(done => setTimeout(done, ms));
const isDir = p => fs.statSync(p, {throwIfNoEntry: false})?.isDirectory();

function readSaved() {
    try {
        if (Date.now() - fs.statSync(FILE).mtimeMs > MAX_AGE)
            return [];
        return fs.readFileSync(FILE, 'utf8').split('\n').map(line => line.split('\t')).filter(f => f.length === 4)
            .map(([id, run, cwd, cmd]) => ({id, run: run === '1', cwd, cmd}));
    } catch {
        return [];
    }
}

// mkdir is atomic: when several windows (or the zsh hook) want the same terminal, only one gets it.
function claim(id) {
    const dir = path.join(STATE, 'vscode-resume.claimed');
    try {
        fs.mkdirSync(dir, {recursive: true});
        fs.mkdirSync(path.join(dir, id));
        return true;
    } catch {
        return false;
    }
}

// Terminals VS Code brought back by itself: {terminal, cwd, busy}
async function openTerminals() {
    const out = [];
    for (const terminal of vscode.window.terminals) {
        const pid = await Promise.race([terminal.processId, sleep(2000)]);
        try {
            const stat = fs.readFileSync(`/proc/${pid}/stat`, 'utf8');
            const f = stat.slice(stat.lastIndexOf(')') + 2).split(' ');
            out.push({terminal, cwd: fs.readlinkSync(`/proc/${pid}/cwd`), busy: f[5] !== f[2]});
        } catch { /* closed meanwhile */ }
    }
    return out;
}

async function send(terminal, saved) {
    if (!saved.cmd)
        return;
    for (let i = 0; i < 20 && !terminal.shellIntegration; i++)      // let the shell finish starting
        await sleep(250);
    terminal.sendText(saved.cmd, saved.run);
}

async function activate() {
    const saved = readSaved();
    if (!saved.length)
        return;
    await sleep(3000);
    const open = await openTerminals();
    const folders = (vscode.workspace.workspaceFolders ?? []).map(f => f.uri.fsPath);
    const inside = cwd => folders.some(f => cwd === f || cwd.startsWith(f + path.sep));

    const restore = async list => {
        const sends = [];
        for (const s of list) {
            const i = open.findIndex(o => o.cwd === s.cwd);
            if (i >= 0) {
                const [o] = open.splice(i, 1);
                if (claim(s.id) && !o.busy)
                    sends.push(send(o.terminal, s));
            } else if (isDir(s.cwd) && claim(s.id)) {
                // the variable tells the zsh hook that this terminal is taken care of
                const terminal = vscode.window.createTerminal({cwd: s.cwd, env: {_FUKUGEN_OFFERED: '1'}});
                terminal.show(true);
                sends.push(send(terminal, s));
            }
        }
        await Promise.all(sends);
    };
    await restore(saved.filter(s => inside(s.cwd)));
    await sleep(12000);         // other windows had time to take theirs: the rest belongs to no open folder
    await restore(saved.filter(s => !inside(s.cwd)));
}

module.exports = {activate};
