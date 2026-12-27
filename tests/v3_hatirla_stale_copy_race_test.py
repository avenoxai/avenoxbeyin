import unittest

from v3_hatirla_test import WindowCase, hatirla

class InFlightQueryTest(WindowCase):
    def change_query(self, w):
        self.finish(w)  # the first index refresh
        self.ask(w, 'alpha')
        self.finish(w)
        self.assertEqual((self.listing.items, self.listing.chosen), ([hatirla.row_text(self.result('alpha'))], (0,)))
        self.ask(w, 'beta')

    def test_double_enter_while_new_query_is_searching_never_copies_previous_results(self):
        def script(w):
            self.change_query(w)
            w.key('<Return>')
            self.assertEqual((self.copied, self.listing.items), ([], []))
            self.assertEqual(self.status(w), 'Aranıyor…')
            self.assertEqual(len(self.pending), 1)
            self.finish(w)
            self.assertEqual(self.listing.items, [hatirla.row_text(self.result('beta'))])
            w.key('<Return>')
            self.assertEqual(self.copied, ['beta'])
        self.run_window(script)

    def test_copy_button_while_new_query_is_searching_never_copies_previous_results(self):
        def script(w):
            self.change_query(w)
            w.label('Kopyala').handlers['<Button-1>'](None)
            self.listing.handlers['<Double-Button-1>'](None)
            self.assertEqual(self.copied, [])
            self.ask(w, '')  # clearing the query while the answer is in flight cancels it
            self.finish(w)
            self.assertEqual(self.listing.items, [])
        self.run_window(script)

    def test_refresh_search_keeps_current_results_visible_until_answer_arrives(self):
        def script(w):
            self.ask(w, 'alpha')
            for _ in range(3):  # the search beats the refresh; the refreshed index starts the search again
                self.finish(w)
                self.assertEqual((self.listing.items, self.listing.chosen),
                                 ([hatirla.row_text(self.result('alpha'))], (0,)))
            self.assertEqual(self.asked, ['alpha', 'alpha'])
        self.run_window(script)

if __name__ == "__main__":
    unittest.main()
