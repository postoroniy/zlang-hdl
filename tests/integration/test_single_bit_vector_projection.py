"""Singleton packed bit-vector projection is legal across actual RTL tools."""

import pytest

from tests.simulation.differential import run_differential
from tests.support.stdlib_formal import run
from zlang.backend.systemverilog import emit
from zlang.compiler import compile_source
from zlang.ir.formal import FormalStatus, ProofMode


SOURCE = '''struct Flag { value:bit }
union Choice { Off On }
module Top {clock clk reset rst in a:bit in en:bit out y:bit
 out field,tag,written:bit
 reg flag:Flag=Flag{value=0}
 reg choice_reg:Choice=Choice.Off
 reg lane:vec<1,bit>=[0]
 flag <- Flag{value=a}
 choice_reg <- a ? Choice.On : Choice.Off
 when en {lane[0] <- a}
 field=flag.value
 tag=match choice_reg {Choice.Off=>0 Choice.On=>1}
 written=lane[0]
 reg values:vec<1,bit>=[0]
 values <- [a]
 y=values[0]}
'''


def test_single_bit_vector_projection_native_and_sv(tmp_path):
    path = tmp_path/'top.zhl'
    path.write_text(SOURCE)
    events = [{'set': {'a': i % 2, 'en': int(i % 3 != 0)}, 'reset': {'rst': i == 0}, 'edges': ['clk']}
              for i in range(12)]
    trace = run_differential(path,top='Top',directory=tmp_path,events=events)
    assert trace.native == trace.direct_sv


@pytest.mark.parametrize('nested', (False, True))
def test_single_bit_vector_projection_universal_actual_rtl(tmp_path, nested):
    text = SOURCE.replace('values:vec<1,bit>=[0]','values:vec<1,vec<1,bit>>=[[0]]').replace(
        'values <- [a]', 'values <- [[a]]').replace('values[0]', 'values[0][0]') if nested else SOURCE
    rtl = emit(compile_source(text).ir)
    contract = '''module contract(input clk,rst,a,en);
 wire y,field,tag,written; Top dut(.*); reg value,held,started=0;
 always @(posedge clk) begin
 started<=1; if(!started) assume(rst);
 if(started) begin
   assert(y==value); assert(field==value); assert(tag==value); assert(written==held);
 end
 value<=rst ? 1'b0 : a;
 if(rst) held<=0; else if(en) held<=a;
 end endmodule'''
    result = run(rtl,contract,tmp_path,ProofMode.PROVE)
    assert result.status is FormalStatus.PROVEN, result.reason


# Context sizing must not remove high bits before a packed scalar projection.
def _packed_context_source(width):
    high, low = width - 1, max(0, width - 2)
    aggregate_width = max(2, width)
    # A singleton scalar still exercises a real two-field aggregate.
    raw_word = "concat(raw,raw)" if width == 1 else "raw"
    mask_word = "concat(mask,mask)" if width == 1 else "mask"
    tuple_type = f"(bits<{aggregate_width - 1}>,bit)"
    vector_type = f"vec<{aggregate_width},bit>"
    return f"""struct Pair {{ flag:bit pad:bits<{aggregate_width - 1}> }}
module SliceContext {{
 in raw,mask:bits<{width}> in a,b,choose:bit
 out plain,signed_pair,compound,tuple_pair,struct_pair,vector_pair:bits<2>
 signed_word=bitcast<sint<{width}>>(raw)
 plain=bitcast<bits<2>>([bitcast<bit>(raw[{low}])|a,bitcast<bit>(raw[{high}])|b])
 signed_pair=bitcast<bits<2>>([bitcast<bit>(signed_word[{low}])|a,bitcast<bit>(signed_word[{high}])|b])
 compound=bitcast<bits<2>>([bitcast<bit>((raw^mask)[{low}])|a,bitcast<bit>((raw^mask)[{high}])|b])
 tuple_pair=bitcast<bits<2>>([(choose ? unpack<{tuple_type}>({raw_word}) : unpack<{tuple_type}>({mask_word}))[1]|a,a])
 struct_pair=bitcast<bits<2>>([(choose ? unpack<Pair>({raw_word}) : unpack<Pair>({mask_word})).flag|a,a])
 vector_pair=bitcast<bits<2>>([(choose ? unpack<{vector_type}>({raw_word}) : unpack<{vector_type}>({mask_word}))[{aggregate_width - 1}]|a,a])
}}"""


_BASE_OUTPUTS = ("plain", "signed_pair", "compound")
_AGGREGATE_OUTPUTS = ("tuple_pair", "struct_pair", "vector_pair")


@pytest.mark.parametrize("width", (1, 2, 8, 65))
def test_packed_static_slices_match_independent_reference_in_all_engines(
    tmp_path, width
):
    import itertools
    import shutil
    import subprocess
    from zlang import sim
    from zlang.formal import run_verilog_formal

    for tool in ("iverilog", "vvp", "verilator", "yosys", "sby", "z3"):
        assert shutil.which(tool), f"required tool unavailable: {tool}"
    source = _packed_context_source(width)
    path = tmp_path / "slice.zhl"
    path.write_text(source)
    high, low = width - 1, max(0, width - 2)
    maximum = (1 << width) - 1
    values = (
        range(1 << width)
        if width <= 2
        else (0, 1, maximum, 1 << high, 1 << low, maximum ^ 1)
    )
    masks = range(1 << width) if width <= 2 else (0, maximum, 1 << high)
    vectors = list(itertools.product(values, masks, (0, 1), (0, 1), (0, 1)))

    def expected(raw, mask, a, b, choose):
        def pair(value):
            return (((value >> high) & 1) | b) * 2 + (((value >> low) & 1) | a)

        selected = raw if choose else mask
        aggregate = (a << 1) | ((selected >> high) & 1) | a
        return {
            "plain": pair(raw),
            "signed_pair": pair(raw),
            "compound": pair(raw ^ mask),
            **dict.fromkeys(_AGGREGATE_OUTPUTS, aggregate),
        }

    events = [
        {"set": dict(zip(("raw", "mask", "a", "b", "choose"), row))}
        for row in vectors
    ]
    trace = run_differential(
        path, top="SliceContext", directory=tmp_path, events=events, timeout=30
    )
    for backend in (trace.native, trace.direct_sv):
        for observed, row in zip(backend, vectors, strict=True):
            assert observed == expected(*row)
    rtl = tmp_path / "slice.sv"
    rtl.write_text(emit(compile_source(source).ir))
    checks = []
    for raw, mask, a, b, choose in vectors:
        checks.append(
            f"raw={width}'h{raw:x};mask={width}'h{mask:x};a={a};b={b};choose={choose};#1;"
        )
        for output, value in expected(raw, mask, a, b, choose).items():
            checks.append(f'if({output}!==2\'d{value})$fatal(1,"{output}");')
    checks.append("raw='x;mask=0;a=0;b=0;choose=1;#1;")
    for output in _BASE_OUTPUTS:
        checks.append(f'if({output}!==2\'bxx)$fatal(1,"X slice {output}");')
    for output in _AGGREGATE_OUTPUTS:
        checks.append(f'if({output}!==2\'b0x)$fatal(1,"X field {output}");')
    checks.append("raw=0;mask='1;choose='x;#1;")
    for output in _AGGREGATE_OUTPUTS:
        checks.append(f'if({output}!==2\'b0x)$fatal(1,"X selector {output}");')
    checks.append("raw='z;choose=1;a=1;b=1;#1;")
    for output in (*_BASE_OUTPUTS, *_AGGREGATE_OUTPUTS):
        checks.append(f'if({output}!==2\'b11)$fatal(1,"controlling OR {output}");')
    outputs = ",".join((*_BASE_OUTPUTS, *_AGGREGATE_OUTPUTS))
    tb = tmp_path / "tb.sv"
    tb.write_text(
        f"module tb;reg[{width - 1}:0]raw,mask;reg a,b,choose;wire[1:0]{outputs};SliceContext dut(.*);initial begin "
        + "".join(checks)
        + "$finish;end endmodule"
    )
    # Exercise the original RTL and the actual Yosys-lowered netlist against
    # the same independent observations. Original simulators alone miss this bug.
    subprocess.run(
        ["yosys", "-Q", "-T", "-p",
         "read_verilog -sv slice.sv; hierarchy -top SliceContext; proc; opt; "
         "check -assert; write_verilog -noattr synthesized.v"],
        cwd=tmp_path, check=True, capture_output=True, timeout=30,
    )
    for implementation in (rtl, tmp_path / "synthesized.v"):
        executable = tmp_path / (implementation.stem + ".sim")
        subprocess.run(
            ["iverilog", "-g2012", "-s", "tb", "-o", str(executable),
             str(implementation), str(tb)],
            check=True, capture_output=True, timeout=30,
        )
        subprocess.run(
            ["vvp", str(executable)], check=True, capture_output=True, timeout=30
        )
    with sim.compile(path, logic_state=True).create() as dut:
        for key, value in {"mask": 0, "a": 0, "b": 0, "choose": 1}.items():
            dut.set(key, value)
        for tag in ("u", "x"):
            dut.set_logic("raw", tag * width)
            observed = dut.eval()
            assert all(observed[key].to_bits() == tag * 2 for key in _BASE_OUTPUTS)
            assert all(observed[key].to_bits() == "0" + tag for key in _AGGREGATE_OUTPUTS)
        dut.set("raw", 0)
        dut.set("mask", maximum)
        dut.set_logic("choose", "x")
        assert all(dut.eval()[key].to_bits() == "0x" for key in _AGGREGATE_OUTPUTS)
        dut.set("choose", 1)
        dut.set_logic("raw", "x" * width)
        dut.set("a", 1)
        dut.set("b", 1)
        assert all(value.to_bits() == "11" for value in dut.eval().values())
    contract = f"""module contract(input[{width - 1}:0]raw,mask,input a,b,choose);
 wire[1:0]{outputs};wire[{width - 1}:0]w=raw^mask;
 wire[{width - 1}:0]selected=choose?raw:mask;
 SliceContext dut(.*);
 always @* begin
 assert(plain=={{raw[{high}]|b,raw[{low}]|a}});
 assert(signed_pair=={{raw[{high}]|b,raw[{low}]|a}});
 assert(compound=={{w[{high}]|b,w[{low}]|a}});
 assert(tuple_pair=={{a,selected[{high}]|a}});
 assert(struct_pair=={{a,selected[{high}]|a}});
 assert(vector_pair=={{a,selected[{high}]|a}});
 end endmodule"""
    proof = run_verilog_formal(
        rtl.read_text() + contract,
        top="contract", property_id="slice.context", mode=ProofMode.PROVE,
        depth=8, timeout_seconds=30, solver="z3", systemverilog=True,
        flatten=True, work_directory=tmp_path / "proof",
    )
    assert proof.status is FormalStatus.PROVEN, proof.reason


def test_packed_slice_old_emission_is_detected_by_independent_formal(
    tmp_path, monkeypatch
):
    from zlang.backend.systemverilog import rendering
    from zlang.formal import run_verilog_formal

    source = _packed_context_source(2)
    with monkeypatch.context() as patch:
        patch.setattr(
            rendering,
            "_slice",
            lambda value,
            msb,
            lsb,
            source_width: f"{msb - lsb + 1}'(($unsigned({value})) >> {lsb})",
        )
        broken = emit(compile_source(source).ir)
    contract = """module contract(input[1:0]raw,mask,input a,b,choose);
 wire[1:0]plain,signed_pair,compound,tuple_pair,struct_pair,vector_pair;SliceContext dut(.*);
 always @* assert(plain=={raw[1]|b,raw[0]|a});endmodule"""
    result = run_verilog_formal(
        broken + contract,
        top="contract",
        property_id="slice.old-spelling",
        mode=ProofMode.PROVE,
        depth=8,
        timeout_seconds=30,
        solver="z3",
        systemverilog=True,
        flatten=True,
        work_directory=tmp_path / "old",
    )
    assert result.status is FormalStatus.FAILED, result.reason
    clean = emit(compile_source(source).ir)
    result = run_verilog_formal(
        clean + contract.replace("assert(", "assume("),
        top="contract",
        property_id="slice.missing-assertion",
        mode=ProofMode.PROVE,
        depth=8,
        timeout_seconds=30,
        solver="z3",
        systemverilog=True,
        flatten=True,
        work_directory=tmp_path / "missing",
    )
    assert result.status is FormalStatus.UNKNOWN, result.reason

    # Remove each aggregate's width boundary independently. A kill must come
    # from that projection's value assertion, not another output or a tool error.
    from zlang.backend import expression_materialization as materialization
    from zlang.ir import expressions as expr
    from zlang.ir import types as ir_types

    planner = materialization.plan_materialization
    for output, type_class in zip(
        _AGGREGATE_OUTPUTS,
        (ir_types.TupleType, ir_types.StructType, ir_types.VecType),
        strict=True,
    ):
        removed = []

        def missing_projection_boundary(*args, **kwargs):
            planned = planner(*args, **kwargs)
            victims = tuple(
                item for item in planned
                if isinstance(item.expression, expr.Mux)
                and isinstance(item.expression.type, type_class)
            )
            removed.extend(victims)
            return tuple(item for item in planned if item not in victims)

        with monkeypatch.context() as patch:
            patch.setattr(materialization, "plan_materialization", missing_projection_boundary)
            broken = emit(compile_source(source).ir)
        assert removed, f"mutation did not reach {output}"
        assert broken != clean
        contract = f"""module contract(input[1:0]raw,mask,input a,b,choose);
 wire[1:0]plain,signed_pair,compound,tuple_pair,struct_pair,vector_pair;
 wire[1:0]selected=choose?raw:mask;SliceContext dut(.*);
 always @* assert({output}=={{a,selected[1]|a}});endmodule"""
        result = run_verilog_formal(
            broken + contract,
            top="contract", property_id=f"slice.missing-{output}", mode=ProofMode.PROVE,
            depth=8, timeout_seconds=30, solver="z3", systemverilog=True,
            flatten=True, work_directory=tmp_path / output,
        )
        assert result.status is FormalStatus.FAILED, result.reason
        assert result.counterexample is not None
    assert emit(compile_source(source).ir) == clean
