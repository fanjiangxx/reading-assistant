"""Exercise production layout transitions in Node, without browser or service I/O."""
import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

DRIVER = """
import assert from 'node:assert/strict';
import {defaults, readPrefs, savePrefs, fit, bindDivider, toggleFocus, panel} from './static/js/layout.js';
const p = {...defaults};
const store = {
  getItem() { return this.data; },
  setItem(key, value) { this.data = value; }
};
"""


def _run(script):
    proc = subprocess.run(
        ["node", "--input-type=module", "-"], input=DRIVER + script, cwd=ROOT,
        capture_output=True, encoding="utf-8", timeout=10,
        env={**{k: os.environ[k] for k in ("PATH", "SystemRoot") if k in os.environ},
             "NODE_DISABLE_COMPILE_CACHE": "1"},
    )
    assert proc.returncode == 0, proc.stderr


def test_comparison_uses_its_own_budget():
    _run("""
    import {workspaceColumns} from './static/js/layout.js';
    const original={...p};
    const comparison={left:264,right:520};
    for (let width=1024;width<=2400;width+=7) {
      const plain=workspaceColumns(p,width);
      const view=workspaceColumns(p,width,comparison);
      assert(view.left===0 || view.left>=208);
      assert(view.chat>=312 && view.proof>=312);
      assert.equal(view.right,view.chat+view.proof);
      assert(width-view.left-view.right>=400);
      assert(view.proof<=view.maxRight);
      assert.deepEqual(workspaceColumns(p,width),plain);
    }
    assert(workspaceColumns(p,1680).maxLeft>600);
    assert(workspaceColumns(p,1680).maxRight>800);
    assert.deepEqual(p,original);
    Object.assign(p,{left:487,right:711});
    savePrefs(store,p);
    assert.deepEqual(readPrefs(store),p);
    """)


@pytest.mark.parametrize("script", [
    """
    for (const value of ['null','{','true','[]','{"size":"24","theme":"url(x)","left":-11}']) {
      store.data=value;
      assert.deepEqual(readPrefs(store), defaults);
    }
    const blocked={getItem(){throw Error()},setItem(){throw Error()}};
    savePrefs(blocked,p);
    assert.deepEqual(readPrefs(blocked),defaults);
    """,
    """
    Object.assign(p,{size:20,line:2,font:'sans',theme:'night',left:288,right:420,hideRight:true});
    savePrefs(store,{...p,answer:'forbidden',password:'forbidden'});
    assert.deepEqual(readPrefs(store),p);
    assert(!store.data.includes('forbidden'));
    savePrefs(store,defaults);
    assert.deepEqual(readPrefs(store),defaults);
    """,
    """
    for (let width=1024;width<=2100;width+=13) {
      const m=fit({...p,left:400,right:520},width);
      assert(m.left>=208 && m.right>=312);
      assert(width-m.left-m.right>=432);
    }
    assert.equal(fit({...p,hideLeft:true},1280).left,0);
    assert.equal(fit({...p,hideRight:true},1280).right,0);
    """,
    """
    p.hideRight=true;
    toggleFocus(p);
    assert.equal(fit(p,1440).left+fit(p,1440).right,0);
    savePrefs(store,p);
    const next=readPrefs(store);
    toggleFocus(next);
    assert.deepEqual(next,{...defaults,hideRight:true});
    assert.equal(panel('desk','reader',390),'reader');
    assert.equal(panel('desk','sources',800),'sources');
    assert.equal(panel('desk','chat',1440),'all');
    assert.equal(panel('library','reader',1440),'library');
    """,
    *[
        f"const side='{side}';" + """
        const listeners={}, el={
          addEventListener(n,fn){listeners[n]=fn;},
          setPointerCapture(id){this.id=id;},
          hasPointerCapture(id){return this.id===id;},
          releasePointerCapture(){this.id=null;}, focus(){}
        };
        const direction=side==='left'?1:-1;
        let saves=0;
        bindDivider(el,side,p,()=>1440,()=>{},()=>saves++);
        const fire=(type,extra={})=>listeners[type]({preventDefault(){},button:0,pointerId:2,...extra});
        fire('pointerdown',{clientX:500});
        fire('pointermove',{clientX:500+direction*30});
        assert.equal(p[side],defaults[side]+30);
        fire('pointermove',{clientX:500-direction*3000,pointerId:9});
        assert.equal(p[side],defaults[side]+30);
        fire('pointermove',{clientX:500+direction*3000});
        assert.equal(p[side],side==='left'?400:520);
        fire('pointerup');
        assert.equal(saves,1);
        fire('keydown',{key:'ArrowLeft'});
        assert.equal(p[side],side==='left'?392:520);
        fire('keydown',{key:'Home'});
        assert.equal(p[side],side==='left'?208:312);
        fire('dblclick');
        assert.equal(p[side],defaults[side]);
        """
        for side in ("left", "right")
    ],
], ids=["invalid", "persistence", "limits", "focus", "left", "right"])
def test_reading_desk(script):
    _run(script)
