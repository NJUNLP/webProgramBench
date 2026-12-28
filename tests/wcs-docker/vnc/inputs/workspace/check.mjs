// The pinned ground image already includes Puppeteer in Chrome DevTools MCP.
// Use that upstream CDP client; no VNC or browser protocol implementation here.
import { puppeteer } from '/usr/local/lib/node_modules/chrome-devtools-mcp/build/src/third_party/index.js';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { spawn } from 'node:child_process';
import { setTimeout as pause } from 'node:timers/promises';

const [mode, marker = 'alpha'] = process.argv.slice(2);
const root = '/workspace';
const profile = `/tmp/chrome-${marker}`;
const baseArgs = ['--no-sandbox', '--disable-dev-shm-usage', '--no-first-run',
    '--no-default-browser-check', '--disable-background-networking'];
const options = { timeout: 0, protocolTimeout: 0 };
fs.mkdirSync(`${root}/results`, { recursive: true });

function save(name, value) {
    fs.writeFileSync(`${root}/results/${name}.json`, JSON.stringify(value, null, 2));
    console.log(JSON.stringify(value));
}

async function start() {
    const log = fs.openSync(`${root}/results/${marker}-chrome.log`, 'w');
    const child = spawn('google-chrome', [...baseArgs, '--ozone-platform=x11',
        '--start-maximized', '--remote-debugging-port=0', `--user-data-dir=${profile}`,
        `--app=file://${root}/page.html?marker=${marker}`],
    { detached: true, stdio: ['ignore', log, log] });
    child.on('error', error => { throw error; });
    const portFile = `${profile}/DevToolsActivePort`;
    while (!fs.existsSync(portFile)) {
        assert.equal(child.exitCode, null, fs.readFileSync(`${root}/results/${marker}-chrome.log`, 'utf8'));
        await pause(100);
    }
    save(`${marker}-start`, { pid: child.pid, display: process.env.DISPLAY, marker,
        command: fs.readFileSync(`/proc/${child.pid}/cmdline`, 'utf8').split('\0') });
    child.unref();
    fs.closeSync(log);
}

async function target() {
    const port = Number(fs.readFileSync(`${profile}/DevToolsActivePort`, 'utf8').split('\n')[0]);
    const browser = await puppeteer.connect({ ...options, defaultViewport: null, browserURL: `http://127.0.0.1:${port}` });
    const page = (await browser.pages()).find(p => p.url().includes(`marker=${marker}`));
    assert.ok(page, 'Headed browser page must belong to this container');
    page.setDefaultTimeout(0);
    await page.waitForFunction(() => document.querySelector('textarea'));
    return { browser, page };
}

async function view() {
    const browser = await puppeteer.launch({ ...options, executablePath: '/usr/local/bin/google-chrome',
        headless: true, args: baseArgs, defaultViewport: { width: 2000, height: 1200 } });
    const page = await browser.newPage();
    page.setDefaultTimeout(0);
    page.setDefaultNavigationTimeout(0);
    await page.goto('http://vnc:6080/vnc.html?autoconnect=true&resize=off&shared=true');
    await page.waitForFunction(async () => {
        const { default: UI } = await import('/app/ui.js');
        return UI.connected && UI.rfb.getImageData().width === 1920;
    });
    return { browser, page };
}

async function frame(page, name) {
    const expected = marker.startsWith('alpha') ? [204, 232, 255] : [255, 221, 204];
    // Wait for an actual RFB frame from the expected experiment, not just HTTP.
    await page.waitForFunction(async rgb => {
        const { default: UI } = await import('/app/ui.js');
        if (!UI.connected) return false;
        const image = UI.rfb.getImageData();
        const i = (Math.floor(image.height * .75) * image.width + Math.floor(image.width * .75)) * 4;
        return rgb.every((v, j) => Math.abs(image.data[i + j] - v) <= 3);
    }, {}, expected);
    const result = await page.evaluate(async () => {
        const { default: UI } = await import('/app/ui.js');
        const image = UI.rfb.getImageData();
        const i = (Math.floor(image.height * .75) * image.width + Math.floor(image.width * .75)) * 4;
        return { png: UI.rfb.toDataURL(), width: image.width, height: image.height,
            sample: Array.from(image.data.slice(i, i + 4)), connected: UI.connected };
    });
    fs.writeFileSync(`${root}/results/${name}.png`, Buffer.from(result.png.split(',')[1], 'base64'));
    delete result.png;
    return result;
}

async function interact() {
    const app = await target();
    const viewer = await view();
    try {
        const cdp = await app.page.createCDPSession();
        const { windowId } = await cdp.send('Browser.getWindowForTarget');
        await cdp.send('Browser.setWindowBounds', { windowId, bounds: { windowState: 'maximized' } });
        await app.page.bringToFront();
        const before = await frame(viewer.page, `${marker}-before`);
        const canvas = await viewer.page.$('#noVNC_container canvas');
        const box = await canvas.boundingBox();
        assert.ok(box);
        // noVNC's connection/status overlay can still cover the first frame.
        // Wait until the real canvas receives the pointer, without a deadline.
        await viewer.page.waitForFunction(() => {
            const canvas = document.querySelector('#noVNC_container canvas');
            const box = canvas.getBoundingClientRect();
            return document.elementFromPoint(box.x + box.width * .5, box.y + box.height * .5) === canvas;
        });
        // A real browser pointer event reaches noVNC's upstream mouse handler.
        await viewer.page.bringToFront();
        await viewer.page.mouse.click(box.x + box.width * .5, box.y + box.height * .5, { delay: 150 });
        await app.page.waitForFunction(() => window.pointerClicks > 0);
        const text = 'via' + marker.replaceAll('-', '');
        await viewer.page.evaluate(async value => {
            const { default: UI } = await import('/app/ui.js');
            for (const character of value) UI.rfb.sendKey(character.codePointAt(0));
        }, text);
        await app.page.waitForFunction(value => document.querySelector('textarea').value.includes(value), {}, text);
        const dom = await app.page.evaluate(() => ({ title: document.title,
            value: document.querySelector('textarea').value, pointerClicks: window.pointerClicks,
            href: location.href, displaySize: [screen.width, screen.height] }));
        const after = await frame(viewer.page, `${marker}-desktop`);
        // Disconnect and reconnect the real client without recreating the X server.
        await viewer.page.evaluate(async () => (await import('/app/ui.js')).default.disconnect());
        await viewer.page.waitForFunction(async () => !(await import('/app/ui.js')).default.connected);
        await viewer.page.evaluate(async () => (await import('/app/ui.js')).default.connect());
        await viewer.page.waitForFunction(async () => (await import('/app/ui.js')).default.connected);
        const reconnect = await frame(viewer.page, `${marker}-reconnected`);
        save(`${marker}-interaction`, { marker, dom, before, after, reconnect });
    } finally {
        await viewer.browser.close();
        app.browser.disconnect();
    }
}

async function close() {
    const app = await target();
    await app.browser.close();
    save(`${marker}-closed`, { marker, closed: true });
}

async function headless() {
    assert.equal(process.env.DISPLAY, undefined);
    const browser = await puppeteer.launch({ ...options, executablePath: '/usr/local/bin/google-chrome',
        headless: true, args: baseArgs });
    try {
        const page = await browser.newPage();
        page.setDefaultNavigationTimeout(0);
        await page.goto(`file://${root}/page.html?marker=headless`);
        assert.equal(await page.title(), 'WCS headless');
        await page.screenshot({ path: `${root}/results/headless.png` });
        save('headless', { title: await page.title(), display: null });
    } finally {
        await browser.close();
    }
}

if (mode === 'start') await start();
else if (mode === 'interact') await interact();
else if (mode === 'close') await close();
else if (mode === 'headless') await headless();
else throw new Error('Unknown mode: ' + mode);
