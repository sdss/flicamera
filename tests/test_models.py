#!/usr/bin/env python
# -*- coding: utf-8 -*-
#
# @Author: José Sánchez-Gallego (gallegoj@uw.edu)
# @Date: 2021-02-13
# @Filename: test_models.py
# @License: BSD 3-clause (http://www.opensource.org/licenses/BSD-3-Clause)

from __future__ import annotations

import pathlib

import numpy
import pytest
from astropy.io import fits

import clu.legacy.types.pvt
from basecam import Exposure
from clu.legacy import TronKey
from clu.legacy.types.keys import Key
from clu.legacy.types.messages import Keyword
from clu.legacy.types.types import PVT, Enum, String

from flicamera.camera import FLICamera
from flicamera.model import APOCards, APOTCCCards, LampCards, flicamera_model


pytestmark = [pytest.mark.asyncio]


@pytest.fixture(autouse=True)
async def set_obervatory(camera_system, monkeypatch):
    camera_system.cameras[0].observatory = "APO"

    # The model is shared by all the tests. Restore it, and its context, afterwards.
    header_model = flicamera_model[0].header_model.copy()
    header_model += [APOTCCCards(), LampCards(), APOCards()]
    monkeypatch.setattr(flicamera_model[0], "header_model", header_model)
    monkeypatch.setattr(flicamera_model, "context", {})

    yield


@pytest.fixture
def actor():
    class Tron:
        models = {
            "tcc": {
                "objSys": TronKey(
                    "objSys",
                    Key("objSys", Enum("ICRS", "FK5", name="sys")),
                    Keyword("objSys", [String("ICRS")]),
                )
            }
        }

    class Actor:
        tron = Tron()

    yield Actor()


async def test_tcc_model(camera_system):
    camera = camera_system.cameras[0]
    exposure = await camera.expose(0.1)

    header = exposure.to_hdu()[1].header
    assert "OBJSYS" in header
    assert header["OBJSYS"] == "UNKNOWN"


async def test_tcc_model_objsys_mount(camera_system, actor):
    camera = camera_system.cameras[0]

    actor.tron.models["tcc"]["objSys"].value = ["Mount"]

    FLICamera.fits_model.context.update({"__actor__": actor})
    camera.fits_model.context.update({"__actor__": actor})

    exposure = await camera.expose(0.1)

    header = exposure.to_hdu()[1].header
    assert "OBJSYS" in header
    assert header["OBJSYS"] == "Mount"
    assert header["RA"] == "NaN"


async def test_tcc_model_objsys_icrs(camera_system, actor):
    camera = camera_system.cameras[0]

    actor.tron.models["tcc"]["objSys"].value = ["ICRS"]
    actor.tron.models["tcc"]["objNetPos"] = TronKey(
        "objNetPos",
        Key(
            "objNetPos",
            PVT(name="az"),
            PVT(name="alt"),
        ),
        Keyword(
            "objNetPos",
            [
                clu.legacy.types.pvt.PVT(pos=121.0, vel=0.0, t=1.0),
                clu.legacy.types.pvt.PVT(pos=0.0, vel=0.0, t=1.0),
            ],
        ),
    )

    FLICamera.fits_model.context.update({"__actor__": actor})
    camera.fits_model.context.update({"__actor__": actor})

    exposure = await camera.expose(0.1)

    header = exposure.to_hdu()[1].header
    assert "OBJSYS" in header
    assert header["OBJSYS"] == "ICRS"
    assert header["RA"] == 121.0


async def test_actor_context_new_camera(camera_system, actor, monkeypatch):
    # The actor updates the context of the class before the cameras are connected.
    actor.tron.models["tcc"]["objSys"].value = ["ICRS"]
    monkeypatch.setitem(FLICamera.fits_model.context, "__actor__", actor)

    camera = FLICamera(
        "ML5678",
        camera_system,
        name="gfa1n",
        camera_params={"observatory": "APO"},
    )
    exposure = Exposure(camera, fits_model=camera.fits_model)
    exposure.exptime = exposure.exptime_n = 0.1

    header = exposure.to_hdu()[1].header
    assert header["OBJSYS"] == "ICRS"


@pytest.mark.parametrize("name", ["gfa1n", "fvc1n"])
async def test_compression(camera_system, actor, monkeypatch, tmp_path, name):
    actor.tron.models["tcc"]["objSys"].value = ["ICRS"]
    monkeypatch.setitem(FLICamera.fits_model.context, "__actor__", actor)

    camera = FLICamera(
        "ML5678",
        camera_system,
        name=name,
        camera_params={"observatory": "APO"},
    )
    exposure = Exposure(camera, fits_model=camera.fits_model)
    exposure.exptime = exposure.exptime_n = 0.1

    # Include the limits of the range, which need BZERO to be stored.
    rng = numpy.random.default_rng(1)
    data = rng.normal(1000, 25, (64, 64)).astype("uint16")
    data[0, :2] = [0, 65535]
    exposure.data = data

    path = tmp_path / "test.fits"
    await exposure.write(path)

    with fits.open(path, disable_image_compression=True) as hdus:
        assert hdus[1].header["ZCMPTYPE"] == "RICE_1"

    # The compression is lossless.
    with fits.open(path) as hdus:
        assert hdus[1].data.dtype == numpy.uint16
        numpy.testing.assert_array_equal(hdus[1].data, data)
        assert hdus[1].header["OBJSYS"] == "ICRS"


async def test_bias_file(camera_system, monkeypatch, tmp_path):
    camera = camera_system.cameras[0]

    monkeypatch.setattr(camera.image_namer, "dirname", str(tmp_path / "{camera.name}"))
    monkeypatch.setattr(camera.image_namer, "camera", None)

    async def get_bias_file(image_type):
        exposure = await camera.expose(0.0, image_type=image_type, write=True)
        header = fits.getheader(exposure.filename, 1)
        return pathlib.Path(exposure.filename).name, header.get("BIASFILE")

    assert (await get_bias_file("object"))[1] == ""

    for _ in range(2):
        bias_name, bias_file = await get_bias_file("bias")
        assert bias_file is None
        assert (await get_bias_file("object"))[1] == bias_name


async def test_window_cards(camera_system):
    camera = camera_system.cameras[0]
    await camera.set_image_area(area=(0, 50, 0, 25))

    exposure = await camera.expose(0.1)
    header = exposure.to_hdu()[1].header

    assert [header[key] for key in ("BEGX", "BEGY", "ENDX", "ENDY")] == [0, 0, 50, 25]
    assert "EDNY" not in header
