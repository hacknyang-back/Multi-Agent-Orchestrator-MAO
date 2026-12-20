"""연습용 대상 저장소 생성. 기존 경로는 건드리지 않는다.  사용: python -m hacknyang.demo_target ~/hn-poc-target [--win]"""
import sys
from pathlib import Path

from .gitops import git

FILES = {
    ".gitignore": "__pycache__/\n.pytest_cache/\n",
    "README.md": "# textkit\n\nHackNyang Orchestrator 연습용 저장소.\n",
    "pyproject.toml": '[project]\nname = "textkit"\nversion = "0.1.0"\n\n[tool.pytest.ini_options]\npythonpath = ["src"]\n',
    "src/textkit/__init__.py": 'def normalize_spaces(text: str) -> str:\n    return " ".join(text.split())\n',
    "tests/test_spaces.py": "from textkit import normalize_spaces\n\n\ndef test_normalize():\n"
                            '    assert normalize_spaces("  a   b ") == "a b"\n',
    # 과제의 원본 검증 테스트. slugify가 생기기 전에는 실패한다.
    "tests/test_slugify.py": "from textkit.slugify import slugify\n\n\ndef test_korean_and_english():\n"
                             '    assert slugify("  Docker   실습  ") == "docker-실습"\n\n\n'
                             'def test_empty():\n    assert slugify("") == ""\n',
}


# 원격 Windows 빌드용 작은 C# 프로그램(--win). 시험은 --self-test로 자기 안에서 하므로 외부 패키지가 없다.
WIN_FILES = {
    ".gitattributes": "* text=auto eol=lf\n",
    "win/SlugTool/SlugTool.csproj": """<Project Sdk="Microsoft.NET.Sdk">
  <PropertyGroup>
    <OutputType>Exe</OutputType>
    <TargetFramework>net8.0</TargetFramework>
    <RollForward>Major</RollForward>
    <Nullable>enable</Nullable>
    <TreatWarningsAsErrors>true</TreatWarningsAsErrors>
  </PropertyGroup>
</Project>
""",
    "win/SlugTool/Program.cs": """using System;
using System.Text;

Console.OutputEncoding = Encoding.UTF8;
static string Slug(string s) => string.Join('-', s.ToLowerInvariant().Split((char[]?)null, StringSplitOptions.RemoveEmptyEntries));

if (args is ["--self-test"])
{
    (string Input, string Want)[] cases = [("  Docker   실습  ", "docker-실습"), ("", ""), ("a\\tb", "a-b")];
    foreach (var (input, want) in cases)
    {
        if (Slug(input) != want)
        {
            Console.Error.WriteLine($"FAIL: '{input}' -> '{Slug(input)}', want '{want}'");
            return 1;
        }
    }
    Console.WriteLine($"{cases.Length} passed");
    return 0;
}
Console.WriteLine(Slug(string.Join(' ', args)));
return 0;
""",
}


def create(path: Path, files=FILES) -> Path:
    if path.exists():
        raise SystemExit(f"{path} 이(가) 이미 있습니다. 기존 폴더는 초기화하지 않습니다.")
    for name, body in files.items():
        f = path / name
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text(body)
    git(path, "init", "-q", "-b", "main")
    git(path, "add", "-A")
    git(path, "commit", "-q", "-m", "textkit 초기 상태")
    return path


if __name__ == "__main__":
    print(create(Path(sys.argv[1]).expanduser(), FILES | WIN_FILES if "--win" in sys.argv else FILES))
