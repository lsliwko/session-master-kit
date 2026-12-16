"""Wall-clock limit on the repetitive merge refusal."""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cases

base = cases.fixture("test-kit-copies-edge")
write = base.write


class Copies(base.Copies):
	"""Check the merge time limit for repetitive files edited on both sides."""
	def test_repetitive_merge_deadline(self):
		"""A file of 20000 identical lines edited on both sides is refused at once instead of running difflib for minutes."""
		import time
		same = "}\n" * 20000
		write(os.path.join(self.R, "rep.txt"), same)
		c = self.copy("k7")
		write(os.path.join(c, "rep.txt"), "x\n" + same)
		write(os.path.join(self.R, "rep.txt"), same + "y\n")
		t0 = time.time()
		self.merge("k7")  # refusal and message are checked in the unit suite
		self.assertLess(time.time() - t0, 60)


if __name__ == "__main__":
	cases.run(Copies)
