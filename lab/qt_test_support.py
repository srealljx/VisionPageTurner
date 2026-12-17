"""One GUI-thread QApplication and deterministic native teardown for Qt tests."""
import os
os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
import atexit
import gc
from PySide6.QtCore import QCoreApplication,QEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid,delete

application=QApplication.instance() or QApplication([])


def shutdown():
    if not isValid(application):return
    # unittest has no application.exec() loop to drain deferred deletion. Keep
    # QApplication alive until every native widget has been destroyed on main.
    for widget in list(application.topLevelWidgets()):
        if not isValid(widget):continue
        worker=getattr(widget,'worker',None)
        if worker is not None and isValid(worker) and worker.isRunning():
            worker.requestInterruption();worker.wait(5000)
        try:widget.close()
        except RuntimeError:pass
        if isValid(widget):widget.deleteLater()
    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
    application.processEvents();gc.collect()
    if isValid(application):delete(application)


atexit.register(shutdown)
