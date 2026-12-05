"""Physical clock/reset mapping groundwork; no stateful extern admission."""
from dataclasses import replace
import shutil
import subprocess

import pytest

from tests.integration.test_external_project_mapping import _project
from zlang import compile_source
from zlang.backend.external import ExternalMappingError, ExternalPhysicalMapping, load_profile_external_mappings
from zlang.backend.systemverilog.emitter import _emit_external_wrapper
from zlang.backend.systemverilog.errors import SystemVerilogEmissionError
from zlang.compiler import compile_file
from zlang.ir.cdc import ClockDomain, ResetMode, ResetPolarity
from zlang.ir.external import ExternalModuleContract
from zlang.workspace import WorkspaceError, load_project_workspace, update_project_lock


SOURCE = '''interface Pins {
 clock clk async reset rst_n @clk {polarity active_low release externally_synchronized}
 in a:u8 out q:u8
}
module Model:Pins { q=a }
'''
HDL = '''module Memory(input wire clk_i, input wire reset_b,
 input wire [7:0] din, output reg [7:0] dout);
 always @(posedge clk_i or negedge reset_b)
  if (!reset_b) dout <= 0; else dout <= din;
endmodule
'''


def mapped():
    model = compile_source(SOURCE, top='Model').ir
    contract = ExternalModuleContract('Leaf', model.module_signature, 'test-only')
    mapping = ExternalPhysicalMapping.from_text(
        backend='direct_systemverilog', logical_extern_identity=contract.semantic_identity,
        physical_module_name='Memory', source_text=HDL,
        port_map=(('clk', 'clk_i'), ('rst_n', 'reset_b'), ('a', 'din'), ('q', 'dout')),
    )
    return replace(model, external_contract=contract), mapping


def test_mapped_clock_and_reset_drive_actual_wrapper(tmp_path):
    model, mapping = mapped()
    mapping.validate(model.external_contract, backend='direct_systemverilog')
    wrapper = _emit_external_wrapper(model, 'Leaf', mapping)
    for wire in ('.clk_i(clk)', '.reset_b(rst_n)', '.din(a)', '.dout(q)'):
        assert wire in wrapper
    iverilog, vvp = shutil.which('iverilog'), shutil.which('vvp')
    if not iverilog or not vvp:
        pytest.skip('Icarus tools unavailable')
    rtl = tmp_path / 'wrapper.sv'
    rtl.write_text(HDL + wrapper)
    bench = tmp_path / 'tb.sv'
    bench.write_text('''module tb;
reg clk=0,rst_n=1;reg [7:0] a=0;wire [7:0] q; Leaf dut(.*);
initial begin rst_n=0;#1;if(q!==0)$fatal;rst_n=1;a=37;#1;
if(q!==0)$fatal;clk=1;#1;if(q!==37)$fatal;clk=0;rst_n=0;#1;if(q!==0)$fatal;$finish;end
endmodule
''')
    output = tmp_path / 'tb'
    subprocess.run([iverilog, '-g2012','-s','tb','-o',str(output),str(rtl),str(bench)],check=True,timeout=30)
    subprocess.run([vvp,str(output)],check=True,timeout=30)


@pytest.mark.parametrize('removed', ['clk', 'rst_n', 'a', 'q'])
def test_missing_clock_reset_or_data_mapping_rejected(removed):
    model, mapping = mapped()
    bad = replace(mapping, port_map=tuple(p for p in mapping.port_map if p[0] != removed))
    with pytest.raises(ExternalMappingError, match='must be'):
        bad.validate(model.external_contract, backend='direct_systemverilog')


def test_physical_pins_must_not_alias():
    _, mapping = mapped()
    with pytest.raises(ExternalMappingError, match='duplicates'):
        replace(mapping, port_map=(('clk','pin'),('rst_n','pin'),('a','din'),('q','dout')))


def test_locked_profile_resolves_clock_and_reset(tmp_path):
    manifest, source, physical = _project(tmp_path)
    manifest.write_text(manifest.read_text() + 'clk="clock_pin"\nrst_n="reset_pin"\n')
    update_project_lock(manifest)
    result = compile_file(source, project=manifest, profile='release')
    child = result.ir.children[0]
    domain = ClockDomain('clk','rst_n',reset_mode=ResetMode.ASYNCHRONOUS,
                         reset_polarity=ResetPolarity.ACTIVE_LOW)
    signature = replace(child.external_contract.signature, clock_domains=(domain,))
    contract = replace(child.external_contract, signature=signature, semantic_identity='')
    typed = replace(result.ir, children=(replace(child, external_contract=contract),))
    workspace = load_project_workspace(source, project=manifest)
    mapping, = load_profile_external_mappings(workspace.manifest, workspace.lock, 'release', typed)
    assert mapping.port_map == (('clk','clock_pin'),('rst_n','reset_pin'),('a','lhs'),('b','rhs'),('y','result'))
    physical.write_text(physical.read_text() + '\n// changed\n')
    with pytest.raises(WorkspaceError, match='dirty'):
        load_project_workspace(source, project=manifest)


def test_clock_polarity_is_bound_to_identity_and_wrapper():
    model, mapping = mapped()
    domain = model.clock_domains[0]
    changed = replace(domain, reset_polarity=ResetPolarity.ACTIVE_HIGH)
    signature = replace(model.external_contract.signature, clock_domains=(changed,))
    contract = replace(model.external_contract, signature=signature, semantic_identity='')
    with pytest.raises(ExternalMappingError, match='identity'):
        mapping.validate(contract, backend='direct_systemverilog')
    with pytest.raises(SystemVerilogEmissionError, match='clock/reset contract'):
        _emit_external_wrapper(replace(model, clock_domains=(changed,)), 'Leaf', mapping)


@pytest.mark.parametrize(('policy', 'expected'), [('old', 6), ('new', 20), ('no_change', 9)])
def test_independent_one_port_model_and_physical_wrapper(tmp_path, policy, expected):
    """Reference experiment only: the external stateful frontend stays guarded."""
    from zlang import sim

    source = '''interface Pins {
 clock clk reset rst
 in read,write:bit in address:u2 in data:u8 out q:u8
}
module Model:Pins {
 memory table:mem<u8,4> @clk {
  read_write_port p init 6 read_latency 1 collision POLICY
  reset {contents preserve read_data clear}
 }
 table.p.read_enable=read table.p.write_enable=write
 table.p.address=address table.p.write_data=data q=table.p.read_data
}
'''.replace('POLICY', policy)
    src = tmp_path / 'model.zhl'
    src.write_text(source)
    with sim.load(src, top='Model', engine='native') as dut:
        dut.reset('rst', asserted=True)
        dut.edge('clk')
        dut.reset('rst', asserted=False)
        for name, value in {'read': 0, 'write': 1, 'address': 1, 'data': 9}.items():
            dut.set(name, value)
        dut.edge('clk')
        dut.set('write', 0)
        dut.set('read', 1)
        dut.edge('clk')
        dut.eval()
        assert dut.get('q') == 9
        dut.set('address', 2)
        dut.set('write', 1)
        dut.set('data', 20)
        dut.edge('clk')
        dut.eval()
        assert dut.get('q') == expected
        dut.set('write', 0)
        dut.reset('rst', asserted=True)
        dut.edge('clk')
        dut.eval()
        assert dut.get('q') == 0
        dut.reset('rst', asserted=False)
        dut.edge('clk')
        dut.eval()
        assert dut.get('q') == 20
    model = compile_source(source, top='Model').ir
    contract = ExternalModuleContract('Leaf', model.module_signature, 'test-only')
    expression = {'old': 'mem[addr]', 'new': '(wr ? din : mem[addr])',
                  'no_change': 'mem[addr]'}[policy]
    read_guard = 'rd && !wr' if policy == 'no_change' else 'rd'
    hdl = f'''module PhysicalRam(input clk_i, input reset_i, input rd, input wr,
input [1:0] addr, input [7:0] din, output reg [7:0] dout);
reg [7:0] mem [0:3]; integer i;
initial for (i=0;i<4;i=i+1) mem[i]=6;
always @(posedge clk_i) begin
 if (reset_i) dout <= 0;
 else begin
  if (wr) mem[addr] <= din;
  if ({read_guard}) dout <= {expression};
 end
end
endmodule
'''
    mapping = ExternalPhysicalMapping.from_text(
        backend='direct_systemverilog', logical_extern_identity=contract.semantic_identity,
        physical_module_name='PhysicalRam', source_text=hdl,
        port_map=(('clk','clk_i'),('rst','reset_i'),('read','rd'),('write','wr'),
                  ('address','addr'),('data','din'),('q','dout')),
    )
    mapping.validate(contract, backend='direct_systemverilog')
    wrapper = _emit_external_wrapper(replace(model, external_contract=contract), 'Leaf', mapping)
    iverilog, vvp = shutil.which('iverilog'), shutil.which('vvp')
    if not iverilog or not vvp:
        pytest.skip('Icarus tools unavailable')
    rtl = tmp_path / 'physical.sv'
    rtl.write_text(hdl + wrapper)
    bench = tmp_path / 'tb.sv'
    bench.write_text('''module tb;
reg clk=0,rst=1,read=0,write=0;reg [1:0] address=0;reg [7:0] data=0;wire [7:0] q;
Leaf dut(.*); always #5 clk=~clk;
task tick;begin @(posedge clk);#1;end endtask
initial begin
 tick();@(negedge clk);rst=0;write=1;address=1;data=9;tick();
 @(negedge clk);write=0;read=1;tick();if(q!==9)$fatal(1,"first read");
 @(negedge clk);address=2;write=1;data=20;tick();if(q!==EXPECTED)$fatal(1,"collision");
 @(negedge clk);write=0;rst=1;tick();if(q!==0)$fatal(1,"reset");
 @(negedge clk);rst=0;tick();if(q!==20)$fatal(1,"preserved contents");$finish;
end
endmodule
'''.replace('EXPECTED', str(expected)))
    image = tmp_path / 'tb'
    subprocess.run([iverilog,'-g2012','-s','tb','-o',str(image),str(rtl),str(bench)],check=True,timeout=30)
    subprocess.run([vvp,str(image)],check=True,timeout=30)


def test_wrong_physical_reset_polarity_is_observed(tmp_path):
    """A macro wired with the wrong active level must fail the independent bench."""
    model, mapping = mapped()
    mutant = HDL.replace('if (!reset_b)', 'if (reset_b)')
    assert mutant != HDL
    changed = ExternalPhysicalMapping.from_text(
        backend='direct_systemverilog', logical_extern_identity=mapping.logical_extern_identity,
        physical_module_name=mapping.physical_module_name,
        port_map=mapping.port_map, source_text=mutant,
    )
    wrapper = _emit_external_wrapper(model, 'Leaf', changed)
    iverilog, vvp = shutil.which('iverilog'), shutil.which('vvp')
    if not iverilog or not vvp:
        pytest.skip('Icarus tools unavailable')
    rtl = tmp_path / 'mutant.sv'
    rtl.write_text(mutant + wrapper)
    bench = tmp_path / 'tb.sv'
    bench.write_text('''module tb;
reg clk=0,rst_n=1;reg [7:0] a=37;wire [7:0] q; Leaf dut(.*);
initial begin #1;clk=1;#1;if(q!==37)$fatal(1,"wrong reset polarity");$finish;end
endmodule
''')
    image = tmp_path / 'tb'
    subprocess.run([iverilog, '-g2012', '-s', 'tb', '-o', str(image), str(rtl), str(bench)], check=True, timeout=30)
    result = subprocess.run([vvp, str(image)], capture_output=True, text=True, timeout=30)
    assert result.returncode != 0
    assert 'wrong reset polarity' in result.stdout
    rtl.write_text(HDL + _emit_external_wrapper(model, 'Leaf', mapping))
    subprocess.run([iverilog, '-g2012', '-s', 'tb', '-o', str(image), str(rtl), str(bench)], check=True, timeout=30)
    subprocess.run([vvp, str(image)], check=True, timeout=30)
