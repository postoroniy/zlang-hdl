"""Independent public hierarchy and callable triage controls."""
import shutil
import subprocess

import pytest

from zlang.backend.systemverilog import emit

from zlang import sim
from zlang.compiler import compile_source
from zlang.semantic import SemanticError

PROTOCOL = '''
protocol Bus { role requester role responder
 channel request:rv<u8> requester -> responder
 channel response:rv<u8> responder -> requester }
module Peer {
 clock clk reset rst
 interface bus:Bus.responder @clk
 bus.request.ready=bus.response.ready
 bus.response.valid=bus.request.valid
 bus.response.payload=bus.request.payload
}
'''
CONTROL = PROTOCOL + '''
module Top { clock clk reset rst in a:u8 in b:u8 out x:u8 out y:u8
 p:Peer q:Peer
 p.bus.request.valid=1 p.bus.request.payload=a p.bus.response.ready=1
 q.bus.request.valid=1 q.bus.request.payload=b q.bus.response.ready=1
 x=p.bus.response.payload y=q.bus.response.payload }
'''
INDEXED = PROTOCOL + '''
module Top { clock clk reset rst in a:vec<2,u8> out x:u8
 p[2]:Peer
 generate(i in 0..2) {
  p[i].bus.request.valid=1 p[i].bus.request.payload=a[i]
  p[i].bus.response.ready=1
 }
 x=p[0].bus.response.payload }
'''
RECORD = '''
struct Inner { a:u8 b:u8 }
struct Outer { inner:Inner }
module Cell { in value:Outer out result:u8 result=value.inner.a }
module Top { in x:u8 out y:u8 c:Cell
 c.value=Outer { inner=Inner { a=x b=c.result } } y=c.result }
'''
LEXICAL = '''
fn select<N>(v:vec<N,u8>,key:u3)->u8 {
 reduce(|,generate(i in 0..N)(key==i ? v[i] : 0)) }
module Top {in a:vec<2,u8> out y:vec<2,u8>
 y=generate(i in 0..2) select<N=2>(a,extend<3>(i)) }
'''

def run(tmp_path,source,inputs,outputs):
    path = tmp_path / 'top.zhl'
    path.write_text(source)
    with sim.compile(path).create() as dut:
        for k, v in inputs.items():
            dut.set(k, v)
        dut.eval()
        return {name:dut.get(name) for name in outputs}

def test_named_endpoint_control_and_indexed_admission(tmp_path):
    assert run(tmp_path, CONTROL, {'a': 17, 'b': 249}, ('x', 'y')) == {'x': 17, 'y': 249}
    source = INDEXED.replace('out x:u8', 'out x:u8 out y:u8').replace(
        'x=p[0].bus.response.payload',
        'x=p[0].bus.response.payload y=p[1].bus.response.payload',
    )
    assert run(tmp_path, source, {'a': [17, 249]}, ('x', 'y')) == {'x': 17, 'y': 249}
    assert run(tmp_path, source, {'a': [42, 91]}, ('x', 'y')) == {'x': 42, 'y': 91}
    # Existing public mapping work already supports these generated leaf reads.
    generated=source.replace('out x:u8 out y:u8', 'out x:u8 out y:u8 out lanes:vec<2,u8> out ready_bits:bits<2> out valid_bits:bits<2>').replace(
        'x=p[0].bus.response.payload y=p[1].bus.response.payload',
        'x=p[0].bus.response.payload y=p[1].bus.response.payload '
        'lanes=generate(i in 0..2) p[i].bus.response.payload '
        'ready_bits=concat(p[1].bus.request.ready,p[0].bus.request.ready) '
        'valid_bits=concat(p[1].bus.response.valid,p[0].bus.response.valid)')
    for values in ([17,249],[249,17]):
        observed=run(tmp_path,generated,{'a':values},('lanes','ready_bits','valid_bits'))
        assert list(observed['lanes'])==list(values)
        assert observed['ready_bits']==3 and observed['valid_bits']==3
    for broken, message in (
        (source.replace('p[i].bus.request.valid=1', ''), 'no explicit driver'),
        (source.replace('p[i].bus.request.valid=1', 'p[i].bus.request.valid=1 p[i].bus.request.valid=0'), 'multiple drivers'),
        (source.replace('p[i].bus.request.valid=1', 'p[i].bus.response.valid=1'), 'child-owned'),
        (source.replace('p[i].bus.request.payload=a[i]', 'p[i].bus.request.payload=p[i].bus.response.payload'), 'combinational child dependency cycle'),
    ):
        with pytest.raises(SemanticError, match=message):
            compile_source(broken, top='Top')


def test_indexed_endpoint_actual_rtl(tmp_path):
    iverilog = shutil.which('iverilog')
    vvp = shutil.which('vvp')
    if not iverilog or not vvp:
        pytest.skip('Icarus tools unavailable')
    source = INDEXED.replace('out x:u8', 'out x:u8 out y:u8').replace(
        'x=p[0].bus.response.payload',
        'x=p[0].bus.response.payload y=p[1].bus.response.payload',
    )
    rtl = tmp_path / 'top.sv'
    rtl.write_text(emit(compile_source(source, top='Top').ir))
    bench = tmp_path / 'tb.sv'
    bench.write_text("""module tb;
reg clk=0,rst=0;reg [1:0][7:0] a;wire [7:0] x,y;
Top dut(.*);
initial begin
 a[0]=17;a[1]=249;#1;if(x!==17||y!==249)$fatal(1,"lane alias");
 a[0]=42;a[1]=91;#1;if(x!==42||y!==91)$fatal(1,"lane alias 2");
 $finish;
end
endmodule
""")
    image = tmp_path / 'tb'
    subprocess.run([iverilog, '-g2012', '-s', 'tb', '-o', str(image), str(rtl), str(bench)], check=True, timeout=30)
    subprocess.run([vvp, str(image)], check=True, timeout=30)

def test_separate_record_projection_and_real_cycle(tmp_path):
    assert run(tmp_path,RECORD,{'x':73},('y',))['y'] == 73
    with pytest.raises(SemanticError, match='combinational child dependency cycle'):
        compile_source(RECORD.replace('a=x b=c.result','a=c.result b=x'),top='Top')

def test_callable_lexical_indices_choose_distinct_values(tmp_path):
    assert list(run(tmp_path,LEXICAL,{'a':[17,249]},('y',))['y']) == [17,249]

RAM_2RW = '''
module Top {
 clock clk reset rst
 in ra,wa,rb,wb:bit in aa,ab:u9 in da,db:u32 out qa,qb:u32
 memory table:mem<u32,512> @clk {
  read_write_port a read_write_port b init 0 read_latency 1 collision old
  write_priority a > b
  reset { contents preserve read_data clear }
 }
 table.a.read_enable=ra table.a.write_enable=wa table.a.address=aa table.a.write_data=da
 table.b.read_enable=rb table.b.write_enable=wb table.b.address=ab table.b.write_data=db
 qa=table.a.read_data qb=table.b.read_data
}
'''


def test_native_512x32_2rw_priority_and_preserved_contents(tmp_path):
    path = tmp_path / 'ram.zhl'
    path.write_text(RAM_2RW)
    with sim.compile(path).create() as dut:
        dut.reset('rst', asserted=True)
        dut.edge('clk')
        dut.reset('rst', asserted=False)
        for name, value in {'ra': 1, 'rb': 1, 'wa': 1, 'wb': 1, 'aa': 511,
                            'ab': 511, 'da': 0x1234abcd, 'db': 0xdeadbeef}.items():
            dut.set(name, value)
        dut.edge('clk')
        dut.eval()
        assert (dut.get('qa'), dut.get('qb')) == (0, 0)
        dut.set('wa', 0)
        dut.set('wb', 0)
        dut.edge('clk')
        dut.eval()
        assert (dut.get('qa'), dut.get('qb')) == (0x1234abcd, 0x1234abcd)
        dut.reset('rst', asserted=True)
        dut.edge('clk')
        dut.eval()
        assert (dut.get('qa'), dut.get('qb')) == (0, 0)
        dut.reset('rst', asserted=False)
        dut.edge('clk')
        dut.eval()
        assert (dut.get('qa'), dut.get('qb')) == (0x1234abcd, 0x1234abcd)


def test_rtl_512x32_2rw_priority_and_preserved_contents(tmp_path):
    iverilog = shutil.which('iverilog')
    vvp = shutil.which('vvp')
    if not iverilog or not vvp:
        pytest.skip('Icarus tools unavailable')
    rtl = tmp_path / 'ram.sv'
    rtl.write_text(emit(compile_source(RAM_2RW, top='Top').ir))
    bench = tmp_path / 'tb.sv'
    bench.write_text("""module tb;
reg clk=0,rst=1,ra=0,wa=0,rb=0,wb=0;
reg [8:0] aa=0,ab=0; reg [31:0] da=0,db=0; wire [31:0] qa,qb;
Top dut(.*); always #5 clk=~clk;
task tick; begin @(posedge clk); #1; end endtask
initial begin
 tick(); @(negedge clk);rst=0;ra=1;rb=1;wa=1;wb=1;aa=511;ab=511;da=32'h1234abcd;db=32'hdeadbeef;
 tick();if(qa!==0||qb!==0)$fatal(1,"old value");
 @(negedge clk);wa=0;wb=0;tick();if(qa!==32'h1234abcd||qb!==32'h1234abcd)$fatal(1,"priority");
 @(negedge clk);rst=1;tick();if(qa!==0||qb!==0)$fatal(1,"reset data");
 @(negedge clk);rst=0;tick();if(qa!==32'h1234abcd||qb!==32'h1234abcd)$fatal(1,"preserved contents");
 $finish;
end
endmodule
""")
    image = tmp_path / 'tb'
    subprocess.run([iverilog, '-g2012', '-s', 'tb', '-o', str(image), str(rtl), str(bench)], check=True, timeout=30)
    subprocess.run([vvp, str(image)], check=True, timeout=30)

RAM_1RW = '''
module Top {
 clock clk reset rst
 in read,write:bit in address:u2 in data:u8 out q:u8
 memory table:mem<u8,4> @clk {
  read_write_port p init 6 read_latency 1 collision POLICY
  reset {contents preserve read_data clear}
 }
 table.p.read_enable=read table.p.write_enable=write
 table.p.address=address table.p.write_data=data q=table.p.read_data
}
'''


@pytest.mark.parametrize(('policy', 'expected'), [('old', 6), ('new', 20), ('no_change', 9)])
def test_native_1rw_declared_collision_policy(tmp_path, policy, expected):
    path = tmp_path / 'oneport.zhl'
    path.write_text(RAM_1RW.replace('POLICY', policy))
    with sim.load(path, top='Top', engine='native') as dut:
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


@pytest.mark.parametrize(('policy', 'expected'), [('old', 6), ('new', 20), ('no_change', 9)])
def test_rtl_1rw_declared_collision_policy(tmp_path, policy, expected):
    iverilog, vvp = shutil.which('iverilog'), shutil.which('vvp')
    if not iverilog or not vvp:
        pytest.skip('Icarus tools unavailable')
    rtl = tmp_path / 'oneport.sv'
    rtl.write_text(emit(compile_source(RAM_1RW.replace('POLICY', policy), top='Top').ir))
    bench = tmp_path / 'tb.sv'
    bench.write_text('''module tb;
reg clk=0,rst=1,read=0,write=0; reg [1:0] address=0; reg [7:0] data=0; wire [7:0] q;
Top dut(.*); always #5 clk=~clk;
task tick; begin @(posedge clk); #1; end endtask
initial begin
 tick(); @(negedge clk);rst=0;write=1;address=1;data=9;tick();
 @(negedge clk);write=0;read=1;tick();if(q!==9)$fatal(1,"first read");
 @(negedge clk);address=2;write=1;data=20;tick();if(q!==EXPECTED)$fatal(1,"collision");
 @(negedge clk);write=0;rst=1;tick();if(q!==0)$fatal(1,"reset");
 @(negedge clk);rst=0;tick();if(q!==20)$fatal(1,"preserved contents");
 $finish;
end
endmodule
'''.replace('EXPECTED', str(expected)))
    image = tmp_path / 'tb'
    subprocess.run([iverilog, '-g2012', '-s', 'tb', '-o', str(image), str(rtl), str(bench)], check=True, timeout=30)
    subprocess.run([vvp, str(image)], check=True, timeout=30)


def test_indexed_endpoint_rejects_cross_domain_and_invalid_lane():
    crossing = INDEXED.replace(
        'module Top { clock clk reset rst in a:vec<2,u8> out x:u8',
        'module Top { clock clk reset rst @clk clock other_clk reset other_rst @other_clk '
        'in a:vec<2,u8> @other_clk out x:u8 @clk',
    )
    with pytest.raises(SemanticError, match='reads dynamic value from'):
        compile_source(crossing, top='Top')
    with pytest.raises(SemanticError, match='out of range'):
        compile_source(INDEXED.replace('p[0].bus.response.payload', 'p[2].bus.response.payload'), top='Top')


def test_indexed_endpoint_struct_fields_native_and_rtl(tmp_path):
    source = (
        INDEXED.replace('protocol Bus', 'struct Answer { value:u8 tag:u8 }\nprotocol Bus')
        .replace('channel response:rv<u8>', 'channel response:rv<Answer>')
        .replace('bus.response.payload=bus.request.payload',
                 'bus.response.payload=Answer {value=bus.request.payload tag=3}')
        .replace('out x:u8', 'out x:u8 out y:u8')
        .replace('x=p[0].bus.response.payload',
                 'x=p[0].bus.response.payload.value y=p[1].bus.response.payload.value')
    )
    assert run(tmp_path, source, {'a': [7, 241]}, ('x', 'y')) == {'x': 7, 'y': 241}
    iverilog, vvp = shutil.which('iverilog'), shutil.which('vvp')
    if not iverilog or not vvp:
        pytest.skip('Icarus tools unavailable')
    rtl = tmp_path / 'top.sv'
    rtl.write_text(emit(compile_source(source, top='Top').ir))
    bench = tmp_path / 'tb.sv'
    bench.write_text('''module tb;
reg clk=0,rst=0;reg [1:0][7:0] a;wire [7:0] x,y;
Top dut(.*);
initial begin
 a[0]=7;a[1]=241;#1;if(x!==7||y!==241)$fatal(1,"field/lane alias");
 a[0]=202;a[1]=11;#1;if(x!==202||y!==11)$fatal(1,"field/lane alias 2");
 $finish;
end
endmodule
''')
    image = tmp_path / 'tb'
    subprocess.run([iverilog, '-g2012', '-s', 'tb', '-o', str(image), str(rtl), str(bench)], check=True, timeout=30)
    subprocess.run([vvp, str(image)], check=True, timeout=30)
