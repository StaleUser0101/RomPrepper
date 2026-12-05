"""Preview and processing workspace for Convert to ISO."""

from .chd_page import DiscConversionForm
from .processing.disc_ownership import source_boundary
from .processing.files import UnsafePath, absolute
from .processing.iso import PRESERVATION, IsoOptions, IsoPlan, execute_iso, prepare_iso
from .transfer_page import _size
from .widgets import label


class IsoForm(DiscConversionForm):
    plan_type = IsoPlan
    prepare_plan = staticmethod(prepare_iso)
    execute_plan = staticmethod(execute_iso)

    def __init__(self, manager):
        super().__init__(manager, "iso", "Extract data and audio tracks from compatible CUE/BIN discs.",
                         "CUE descriptors (*.cue *.CUE)")
        self.table.horizontalHeader().resizeSection(1, 62)
        self.delete_sources.setToolTip(
            f"{PRESERVATION} Deletion requires verified data and audio outputs. "
            "Known shared files are protected. References outside the scanned directory cannot be reliably detected."
        )
        loss_warning = label(PRESERVATION, "warning", wrap=True)
        self.options.layout().addWidget(loss_warning)
        loss_warning.hide()
        self.delete_sources.toggled.connect(loss_warning.setVisible)

    def _format_options(self):
        self.wav = self.option("Preserve audio as WAV", True)
        self.wav.setToolTip("When unchecked, audio tracks are kept as raw CDR files.")

    def _options(self):
        individual = self.paths["disc"].value()
        individual = absolute(individual) if individual else None
        destination = self.paths["destination"].value()
        if self.destination_mode.currentIndex() and not destination:
            raise UnsafePath("Choose a custom output folder")
        return IsoOptions(
            source=source_boundary(self.paths["source"].value(), individual),
            individual=individual,
            destination=absolute(destination) if self.destination_mode.currentIndex() else None,
            recursive=self.recursive.isChecked(),
            preserve=self.preserve.isChecked(),
            verify=self.verify.isChecked(),
            replace_existing=self.replace.isChecked(),
            executable=self.store.preferences.executable_paths.get("bchunk", "") if hasattr(self, "store") else "",
            delete_sources=self.delete_sources.isChecked(),
            wav=self.wav.isChecked(),
        )

    def _outputs(self, item):
        return tuple((output.path, output.replacement) for output in item.outputs)

    def _execution_options(self, plan, selected):
        return {"deletion": plan.deletion_approval(selected) if plan.options.delete_sources else None}

    def _selection_summary(self, items, selected):
        size = sum(output.track.size for index in self.model.selected for output in items[index].outputs)
        suffix = f" · {_size(size)} track output"
        if self.plan.options.delete_sources:
            proposed = self.plan.deletion_approval(self.model.selected).originals
            suffix += f" · {len(proposed):,} provisionally eligible source files"
        return suffix

    def _detail_rows(self, plan, index):
        rows = [PRESERVATION]
        if plan.ownership:
            rows.append(f"Ownership boundary (scanned recursively) · {plan.options.source}")
            rows.extend(plan.ownership.issues[:8])
        if plan.tool.path:
            rows.append(f"bchunk {plan.tool.version} · {plan.tool.path}")
        if index.isValid():
            item = plan.candidates[index.row()]
            rows.extend((f"Source · {item.path}", item.issue))
            if item.disc:
                rows.extend(f"Track input · {path}" for path, _ in item.disc.files)
                rows.append(f"Source storage · {_size(sum(stamp.size for _, stamp in item.inputs))}")
                if len(item.disc.files) > 1:
                    rows.append("Split-BIN output content is always verified before publication.")
                for track in item.disc.tracks:
                    indexes = ", ".join(f"INDEX {number:02} at sector {offset:,}" for number, offset in track.indexes)
                    rows.append(f"Track {track.number:02} · {track.mode} · FILE {track.file + 1} · {indexes}")
                    if len(track.indexes) == 2:
                        rows.append("Stored pregap included at the start of this track output.")
                    if track.pregap is not None or track.postgap is not None:
                        rows.append("Declared virtual gap contributes layout only and is omitted from the output.")
            rows.extend(f"Shared reference · {path}" for path in item.shared)
            if item.deletion_issue:
                rows.append(f"Source deletion refused · {item.deletion_issue}")
            rows.extend(f"Proposed source deletion · {original.path}" for original in item.originals)
            if item.outputs:
                rows.extend(f"{output.path} · {_size(output.track.size)} · {output.track.sectors:,} sectors"
                            + (" · existing" if output.location.existing else "") for output in item.outputs)
                rows.append(f"Required working space · {_size(item.storage)}")
            rows.append("Audio output · stereo 44.1 kHz PCM WAV" if plan.options.wav
                        else "Audio output · raw CDR, original sample bytes")
        else:
            rows.extend(f"{item.path.name} · {item.issue or item.deletion_issue or 'Ready'}" for item in plan.candidates[:100])
        return [*rows, *plan.warnings[:20]]
