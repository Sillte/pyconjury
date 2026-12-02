import re
import tomllib
from pathlib import Path
from typing import Mapping, Sequence

from pyconjury.models.errors import PyConjuryError
from pyconjury.models.links import SkillPath


class SkillSearcher:
    def __init__(self, package_folder: Path, *, cli_package_folders: Sequence[Path] = ()) -> None:
        self._package_folder = package_folder
        self._cli_package_folders = cli_package_folders
        self._name_to_folder = self._construct_skill_paths()

    @property
    def package_folder(self) -> Path:
        return self._package_folder

    def _construct_skill_paths(self) -> Mapping[str, Path]:
        name_to_folder: dict[str, Path] = {}
        for skill_file in self._package_folder.glob("**/SKILL.md"):
            skill_name = skill_file.parent.name
            normalized_name = skill_name.casefold()
            if normalized_name in name_to_folder:
                raise PyConjuryError(
                    f"Multiple Skills named {skill_name!r} were found in {self._package_folder}."
                )
            name_to_folder[normalized_name] = skill_file
        return name_to_folder

    @property
    def skills(self) -> Sequence[str]:
        return sorted((path.parent.name for path in self._name_to_folder.values()), key=str.casefold)

    def infer_public_skills(self) -> Sequence[str]:
        return [skill_path.skill_name for skill_path in self.infer_public_skill_paths()]

    def infer_public_skill_paths(self) -> Sequence[SkillPath]:
        cli_commands = self.get_cli_commands()
        return [
            SkillPath(rel_path=skill_file.parent.relative_to(self._package_folder))
            for skill_file in sorted(self._name_to_folder.values(), key=lambda path: path.parent.name.casefold())
            if self._infer_is_public_skill(skill_file, cli_commands)
        ]

    def _infer_is_public_skill(self, skill_file: Path, cli_commands: Sequence[str]) -> bool:
        content = skill_file.read_text(encoding="utf-8")
        for command in cli_commands:
            escaped_command = re.escape(command)
            source_option = r"""(?:--from[ \t]+(?:"[^"]+"|'[^']+'|[^\s`'"]+)[ \t]+)?"""
            invocations = (
                rf"uvx[ \t]+{source_option}{escaped_command}",
                rf"uv[ \t]+tool[ \t]+run[ \t]+{source_option}{escaped_command}",
            )
            for invocation in invocations:
                if re.search(rf"(?<![\w.-]){invocation}(?=$|[\s`'\"])", content):
                    return True
            if self._contains_cli_command_in_code_block(content, command):
                return True
        return False

    def _contains_cli_command_in_code_block(self, content: str, command: str) -> bool:
        command_pattern = re.compile(rf"^[ \t]*(?:\$[ \t]*)?{re.escape(command)}(?=$|[ \t;&|])")
        fence_character: str | None = None
        fence_length = 0

        for line in content.splitlines():
            if fence_character is None:
                opening_fence = re.match(r"^[ \t]{0,3}(`{3,}|~{3,})", line)
                if opening_fence is not None:
                    fence = opening_fence.group(1)
                    fence_character = fence[0]
                    fence_length = len(fence)
                continue

            closing_fence = re.match(
                rf"^[ \t]{{0,3}}{re.escape(fence_character)}{{{fence_length},}}[ \t]*$",
                line,
            )
            if closing_fence is not None:
                fence_character = None
                fence_length = 0
            elif command_pattern.match(line):
                return True

        return False

    def get_cli_commands(self) -> Sequence[str]:
        commands = set(self._read_cli_commands(self._package_folder))
        for package_folder in self._cli_package_folders:
            commands.update(self._read_cli_commands(package_folder))
        workspace = self._read_workspace(self._package_folder)
        if workspace is None:
            return sorted(commands)
        members, excludes = workspace
        for member_pattern in members:
            for member_folder in self._package_folder.glob(member_pattern):
                if not member_folder.is_dir() or self._is_excluded_member(member_folder, excludes):
                    continue
                commands.update(self._read_cli_commands(member_folder))

        return sorted(commands)

    def get_project_cli_commands(self) -> Sequence[str]:
        return self._read_cli_commands(self._package_folder)

    def get_workspace_cli_package_names(self) -> Sequence[str]:
        return [name for name, _ in self.get_workspace_cli_packages()]

    def get_workspace_cli_packages(self) -> Sequence[tuple[str, Path]]:
        workspace = self._read_workspace(self._package_folder)
        if workspace is None:
            return []

        members, excludes = workspace
        packages: dict[str, Path] = {}
        for member_pattern in members:
            for member_folder in self._package_folder.glob(member_pattern):
                if not member_folder.is_dir() or self._is_excluded_member(member_folder, excludes):
                    continue
                pyproject_path = member_folder / "pyproject.toml"
                if not pyproject_path.is_file():
                    continue
                with pyproject_path.open("rb") as pyproject_file:
                    project_metadata = tomllib.load(pyproject_file)
                project = project_metadata.get("project", {})
                scripts = project.get("scripts", {}) if isinstance(project, dict) else {}
                package_name = project.get("name") if isinstance(project, dict) else None
                if isinstance(package_name, str) and package_name and isinstance(scripts, dict) and scripts:
                    packages[package_name] = member_folder.relative_to(self._package_folder)
        return sorted(packages.items())

    def _read_cli_commands(self, package_folder: Path) -> Sequence[str]:
        pyproject_path = package_folder / "pyproject.toml"
        if not pyproject_path.exists():
            return []
        with pyproject_path.open("rb") as pyproject_file:
            project_metadata = tomllib.load(pyproject_file)

        project = project_metadata.get("project", {})
        if not isinstance(project, dict):
            raise ValueError(f"Invalid [project] table in {pyproject_path}.")

        scripts = project.get("scripts", {})
        if not isinstance(scripts, dict):
            raise ValueError(f"Invalid [project.scripts] table in {pyproject_path}.")

        return sorted(scripts)

    def _read_workspace(self, package_folder: Path) -> tuple[Sequence[str], Sequence[str]] | None:
        pyproject_path = package_folder / "pyproject.toml"
        if not pyproject_path.exists():
            return None

        with pyproject_path.open("rb") as pyproject_file:
            project_metadata = tomllib.load(pyproject_file)

        tool = project_metadata.get("tool", {})
        uv = tool.get("uv", {}) if isinstance(tool, dict) else {}
        if uv is not None and not isinstance(uv, dict):
            raise ValueError(f"Invalid [tool.uv] table in {pyproject_path}.")
        workspace = uv.get("workspace") if isinstance(uv, dict) else None
        if workspace is None:
            return None
        if not isinstance(workspace, dict):
            raise ValueError(f"Invalid [tool.uv.workspace] table in {pyproject_path}.")

        members = workspace.get("members", [])
        excludes = workspace.get("exclude", [])
        if not _are_string_sequences(members) or not _are_string_sequences(excludes):
            raise ValueError(f"Invalid workspace members or exclude in {pyproject_path}.")
        return members, excludes

    def _is_excluded_member(self, member_folder: Path, excludes: Sequence[str]) -> bool:
        relative_member = member_folder.relative_to(self._package_folder)
        return any(relative_member.match(pattern) for pattern in excludes)


def _are_string_sequences(value: object) -> bool:
    return isinstance(value, list) and all(isinstance(item, str) for item in value)
