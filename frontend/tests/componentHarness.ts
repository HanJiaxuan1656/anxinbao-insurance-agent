import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { dirname, resolve } from 'node:path';
import { fileURLToPath } from 'node:url';
import vm from 'node:vm';
import React from 'react';
import renderer from 'react-test-renderer';
import ts from 'typescript';

const require = createRequire(import.meta.url);
const sourceRoot = resolve(dirname(fileURLToPath(import.meta.url)), '../src');

// Real React hooks and application modules; replace visual widgets and external
// browser/network boundaries to order requests without reproducing app logic.
export function componentHarness(options = {}) {
  const cache = new Map();
  const components = new Map();
  const storage = new Map(Object.entries(options.sessionStorage ?? {}));
  const sessionStorage = {
    getItem: (key) => storage.get(key) ?? null,
    setItem: (key, value) => storage.set(key, value),
    removeItem: (key) => storage.delete(key),
  };
  const localMap = new Map(Object.entries(options.localStorage ?? {}));
  const localStorage = {
    getItem: (key) => localMap.get(key) ?? null,
    setItem: (key, value) => localMap.set(key, String(value)),
    removeItem: (key) => localMap.delete(key),
  };
  const browser = {
    location: { search: '', pathname: '/advisor' },
    history: { replaceState() {} },
    localStorage,
    addEventListener() {},
    removeEventListener() {},
    ...options.window,
  };
  function widget(name) {
    if (!components.has(name)) {
      const Widget = React.forwardRef((props, ref) => React.createElement(name, { ...props, ref }, props.children));
      components.set(name, Widget);
    }
    return components.get(name);
  }
  components.set('Tabs', React.forwardRef((props, ref) => {
    const activeItem = Array.isArray(props.items)
      ? props.items.find((item) => item.key === props.activeKey) ?? props.items[0]
      : null;
    return React.createElement('Tabs', { ...props, ref }, activeItem ? activeItem.children : props.children);
  }));
  const antd = new Proxy({}, { get: (_, name) => widget(String(name)) });
  antd.Input.TextArea = widget('Input.TextArea');
  antd.Input.Password = widget('Input.Password');
  antd.Typography.Text = widget('Typography.Text');
  antd.Radio.Group = widget('Radio.Group');
  antd.Radio.Button = widget('Radio.Button');
  antd.Checkbox.Group = widget('Checkbox.Group');
  antd.Form.Item = widget('Form.Item');
  antd.Form.useForm = () => [{
    resetFields() {},
    setFieldsValue() {},
    getFieldValue() { return undefined; },
    getFieldsValue() { return {}; },
    validateFields: async () => ({}),
  }];
  const icons = new Proxy({}, { get: (_, name) => widget('Icon.' + String(name)) });

  function load(filename) {
    if (cache.has(filename)) return cache.get(filename).exports;
    const module = { exports: {} };
    cache.set(filename, module);
    const source = readFileSync(filename, 'utf8').replaceAll('import.meta.env', '__vite_env__');
    const code = ts.transpileModule(source, {
      compilerOptions: { module: ts.ModuleKind.CommonJS, target: ts.ScriptTarget.ES2022, jsx: ts.JsxEmit.ReactJSX },
      fileName: filename,
    }).outputText;
    const localRequire = (name) => {
      if (name === 'antd') return antd;
      if (name === '@ant-design/icons') return icons;
      if (name.startsWith('.')) {
        const base = resolve(dirname(filename), name);
        return load(ts.sys.fileExists(base + '.tsx') ? base + '.tsx' : base + '.ts');
      }
      return require(name);
    };
    vm.runInNewContext(code, {
      module, exports: module.exports, require: localRequire, __vite_env__: options.env ?? {},
      window: browser, sessionStorage, localStorage, console, AbortController, DOMException, URLSearchParams, crypto: globalThis.crypto,
      fetch: (...args) => options.fetch(...args),
    }, { filename });
    return module.exports;
  }
  return { load: (name) => load(resolve(sourceRoot, name)), renderer, React, storage };
}

export function deferred() {
  let resolve;
  let reject;
  const promise = new Promise((done, fail) => { resolve = done; reject = fail; });
  return { promise, resolve, reject };
}

export function jsonResponse(value, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
}
